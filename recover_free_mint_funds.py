from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from eth_account import Account
from eth_utils import to_checksum_address

import fund_managed_nft_wallets as funding
from hotspot_radar.config import ROBINHOOD_CHAIN_ID, load_hotspot_settings
from hotspot_radar.http_rpc import HttpRpcClient, hex_quantity
from hotspot_radar.wallet_lifecycle import NATIVE_TRANSFER_GAS_PRICE_MIN_BPS
from hotspot_radar.wallets import WalletPool
from run_hotspot import load_env_file


PRIMARY_REMAINDER_WEI = 2_850_000_000_000_000
CONFIRMATION = "RECOVER_FREE_MINT_BUDGET_4663"


class RecoveryError(RuntimeError):
    pass


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser()
    root.add_argument(
        "--config",
        default="/opt/robinhood-launcher/hotspot_config.json",
    )
    root.add_argument("--env-file", default="/etc/robinhood-launcher.env")
    root.add_argument(
        "--registry",
        default="/var/lib/robinhood-launcher/wallets/registry.json",
    )
    root.add_argument(
        "--audit",
        default="/var/lib/robinhood-launcher/free-mint-recovery.json",
    )
    root.add_argument("--execute", action="store_true")
    root.add_argument("--confirmation", default="")
    return root


def _batch(
    rpc: HttpRpcClient,
    calls: list[tuple[str, list[Any]]],
) -> list[Any]:
    result: list[Any] = []
    for offset in range(0, len(calls), 3):
        result.extend(rpc.batch_call(calls[offset : offset + 3]))
    return result


def _quantity(value: Any) -> int:
    return int(str(value), 16)


def _account(
    pool: WalletPool,
    password: str,
    slot: str,
    expected_address: str,
) -> Any:
    try:
        encrypted = json.loads(
            pool.keyfile_path(slot).read_text(encoding="utf-8")
        )
        private_key = Account.decrypt(encrypted, password)
        account = Account.from_key(private_key)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise RecoveryError(f"cannot unlock {slot}") from exc
    if account.address.casefold() != expected_address.casefold():
        raise RecoveryError(f"keyfile address mismatch for {slot}")
    return account


def _submitted(rpc: HttpRpcClient, tx_hash: str) -> bool:
    try:
        return bool(rpc.receipt(tx_hash) or rpc.transaction(tx_hash))
    except Exception:
        return False


def _wait_receipt(
    primary: HttpRpcClient,
    fallback: HttpRpcClient,
    tx_hash: str,
    timeout_seconds: int = 90,
) -> dict[str, Any] | None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            receipt = primary.receipt(tx_hash)
            if receipt is not None:
                return receipt
        except Exception:
            try:
                receipt = fallback.receipt(tx_hash)
                if receipt is not None:
                    return receipt
            except Exception:
                pass
        time.sleep(0.5)
    return None


def main() -> int:
    args = parser().parse_args()
    if not args.execute or args.confirmation != CONFIRMATION:
        raise RecoveryError("explicit recovery confirmation is required")
    funding._require_service_inactive(funding.SERVICE_NAME)

    load_env_file(args.env_file)
    os.environ["HOTSPOT_WALLET_REGISTRY"] = args.registry
    settings = load_hotspot_settings(args.config)
    pool = WalletPool(args.registry)
    wallets = funding._load_wallets(pool, expected_wallets=60)
    transit = funding._transit_account(settings, pool)
    transit_address = to_checksum_address(transit.address)

    official = HttpRpcClient(
        settings.robinhood_public_rpc_http_url,
        timeout=settings.request_timeout_seconds,
        retries=1,
    )
    primary = HttpRpcClient(
        settings.robinhood_http_url,
        timeout=settings.request_timeout_seconds,
        retries=0,
    )
    audit_path = Path(args.audit)
    try:
        if primary.chain_id() != ROBINHOOD_CHAIN_ID:
            raise RecoveryError("paid dRPC chain ID mismatch")
        if primary.code(transit_address) not in {"", "0x", "0x0"}:
            raise RecoveryError("transit destination is not an EOA")

        addresses = [
            to_checksum_address(str(wallet["address"]))
            for wallet in wallets
        ]
        codes = _batch(
            primary,
            [("eth_getCode", [address, "latest"]) for address in addresses],
        )
        if any(str(code or "0x") not in {"", "0x", "0x0"} for code in codes):
            raise RecoveryError("a managed wallet is not an EOA")
        balances = [
            _quantity(value)
            for value in _batch(
                primary,
                [
                    ("eth_getBalance", [address, "pending"])
                    for address in addresses
                ],
            )
        ]
        pending_nonces = [
            _quantity(value)
            for value in _batch(
                primary,
                [
                    ("eth_getTransactionCount", [address, "pending"])
                    for address in addresses
                ],
            )
        ]
        latest_nonces = [
            _quantity(value)
            for value in _batch(
                primary,
                [
                    ("eth_getTransactionCount", [address, "latest"])
                    for address in addresses
                ],
            )
        ]
        if pending_nonces != latest_nonces:
            raise RecoveryError("a managed wallet has a pending transaction")

        network_gas_price = primary.gas_price()
        gas_price = (
            network_gas_price
            * max(
                NATIVE_TRANSFER_GAS_PRICE_MIN_BPS,
                int(settings.gas_price_multiplier_bps),
            )
            + 9_999
        ) // 10_000
        plan: list[dict[str, Any]] = []
        for wallet, address, balance, nonce in zip(
            wallets,
            addresses,
            balances,
            pending_nonces,
            strict=True,
        ):
            slot = str(wallet["slot"])
            remainder = (
                PRIMARY_REMAINDER_WEI
                if slot in {"wallet-01", "wallet-02"}
                else 0
            )
            estimate = primary.estimate_gas(
                {
                    "from": address,
                    "to": transit_address,
                    "value": "0x1",
                    "data": "0x",
                }
            )
            gas_limit = max(
                21_000,
                (
                    max(21_000, estimate)
                    * int(settings.gas_limit_multiplier_bps)
                    + 9_999
                )
                // 10_000,
            )
            maximum_fee = gas_limit * gas_price
            value = balance - remainder - maximum_fee
            if value <= 0:
                continue
            plan.append(
                {
                    "slot": slot,
                    "address": address,
                    "balance_before_wei": balance,
                    "remainder_target_wei": remainder,
                    "value_wei": value,
                    "nonce": nonce,
                    "gas_limit": gas_limit,
                }
            )

        audit: dict[str, Any] = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "mode": "execute",
            "chain_id": ROBINHOOD_CHAIN_ID,
            "gas_price_wei": gas_price,
            "network_gas_price_wei": network_gas_price,
            "transfer_count": len(plan),
            "planned_recovery_wei": sum(item["value_wei"] for item in plan),
            "transit_balance_before_wei": primary.balance(
                transit_address,
                "latest",
            ),
            "plan": plan,
            "transactions": [],
        }
        funding._atomic_write(audit_path, audit)

        for item in plan:
            funding._require_service_inactive(funding.SERVICE_NAME)
            live_pending = primary.transaction_count(
                item["address"],
                "pending",
            )
            live_latest = primary.transaction_count(
                item["address"],
                "latest",
            )
            if live_pending != item["nonce"] or live_latest != item["nonce"]:
                raise RecoveryError(f"nonce changed for {item['slot']}")
            account = _account(
                pool,
                settings.wallet_keystore_password,
                item["slot"],
                item["address"],
            )
            signed = account.sign_transaction(
                {
                    "chainId": ROBINHOOD_CHAIN_ID,
                    "nonce": item["nonce"],
                    "gasPrice": gas_price,
                    "gas": item["gas_limit"],
                    "to": transit_address,
                    "value": item["value_wei"],
                    "data": "0x",
                }
            )
            raw = getattr(
                signed,
                "raw_transaction",
                getattr(signed, "rawTransaction", None),
            )
            if raw is None:
                raise RecoveryError("signed transaction has no raw bytes")
            tx_hash = funding._hex_bytes(signed.hash)
            row = {
                "slot": item["slot"],
                "value_wei": item["value_wei"],
                "nonce": item["nonce"],
                "tx_hash": tx_hash,
                "status": "prepared",
                "submit_rpc": "drpc",
            }
            audit["transactions"].append(row)
            funding._atomic_write(audit_path, audit)
            try:
                returned = primary.send_raw_transaction(raw)
                if returned.casefold() != tx_hash.casefold():
                    raise RecoveryError("dRPC returned a different hash")
            except Exception:
                row["submit_rpc"] = "official_public"
                try:
                    returned = official.send_raw_transaction(raw)
                    if returned.casefold() != tx_hash.casefold():
                        raise RecoveryError("official RPC returned a different hash")
                except Exception as exc:
                    if not _submitted(official, tx_hash):
                        row["status"] = "broadcast_uncertain"
                        funding._atomic_write(audit_path, audit)
                        raise RecoveryError(
                            f"broadcast uncertain for {item['slot']}"
                        ) from exc
            row["status"] = "broadcast"
            funding._atomic_write(audit_path, audit)
            receipt = _wait_receipt(primary, official, tx_hash)
            if receipt is None:
                row["status"] = "receipt_timeout"
                funding._atomic_write(audit_path, audit)
                raise RecoveryError(f"receipt timeout for {item['slot']}")
            status = _quantity(receipt.get("status", "0x0"))
            row.update(
                {
                    "status": "confirmed" if status == 1 else "reverted",
                    "block_number": _quantity(receipt["blockNumber"]),
                    "gas_used": _quantity(receipt["gasUsed"]),
                    "effective_gas_price_wei": _quantity(
                        receipt.get(
                            "effectiveGasPrice",
                            hex_quantity(gas_price),
                        )
                    ),
                }
            )
            row["fee_wei"] = (
                row["gas_used"] * row["effective_gas_price_wei"]
            )
            funding._atomic_write(audit_path, audit)
            if status != 1:
                raise RecoveryError(f"recovery reverted for {item['slot']}")
            print(
                json.dumps(
                    {
                        "confirmed": len(audit["transactions"]),
                        "total": len(plan),
                        "slot": item["slot"],
                    },
                    separators=(",", ":"),
                ),
                flush=True,
            )

        audit["actual_fee_wei"] = sum(
            int(item["fee_wei"]) for item in audit["transactions"]
        )
        audit["recovered_wei"] = sum(
            int(item["value_wei"]) for item in audit["transactions"]
        )
        audit["transit_balance_after_wei"] = primary.balance(
            transit_address,
            "latest",
        )
        audit["completed_at"] = datetime.now(timezone.utc).isoformat()
        funding._atomic_write(audit_path, audit)
        print(
            json.dumps(
                {
                    "completed": True,
                    "confirmed": len(audit["transactions"]),
                    "recovered_wei": audit["recovered_wei"],
                    "actual_fee_wei": audit["actual_fee_wei"],
                    "transit_balance_after_wei": audit[
                        "transit_balance_after_wei"
                    ],
                },
                separators=(",", ":"),
            )
        )
        return 0
    finally:
        primary.close()
        official.close()


if __name__ == "__main__":
    raise SystemExit(main())
