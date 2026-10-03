from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from eth_account import Account
from eth_utils import is_address, to_checksum_address

from hotspot_radar.config import ROBINHOOD_CHAIN_ID, load_hotspot_settings
from hotspot_radar.http_rpc import (
    HttpRpcClient,
    StickyRpcFailoverClient,
    hex_quantity,
)
from hotspot_radar.wallet_lifecycle import NATIVE_TRANSFER_GAS_PRICE_MIN_BPS
from hotspot_radar.wallets import WalletPool
from run_hotspot import load_env_file


DEFAULT_PRIMARY_TARGET_WEI = 3_000_000_000_000_000
DEFAULT_STANDARD_TARGET_WEI = 150_000_000_000_000
DEFAULT_EXPECTED_WALLETS = 60
DEFAULT_BATCH_SIZE = 3
SERVICE_NAME = "robinhood-launcher.service"
TERMINAL_ORDER_STATES = {
    "cancelled",
    "confirmed",
    "failed",
    "reverted",
    "skipped",
}


class ManagedFundingError(RuntimeError):
    pass


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        description=(
            "Top up managed Robinhood launch wallets to heterogeneous NFT targets "
            "from the encrypted transit wallet"
        )
    )
    root.add_argument(
        "--config",
        default="/opt/robinhood-launcher/hotspot_config.json",
    )
    root.add_argument(
        "--env-file",
        default="/etc/robinhood-launcher.env",
    )
    root.add_argument(
        "--registry",
        default="/var/lib/robinhood-launcher/wallets/registry.json",
    )
    root.add_argument(
        "--status-url",
        default="http://127.0.0.1:8789/api/status",
    )
    root.add_argument(
        "--mint-status-url",
        default="http://127.0.0.1:8789/api/mint/status",
    )
    root.add_argument("--service-name", default=SERVICE_NAME)
    root.add_argument("--expected-wallets", type=int, default=DEFAULT_EXPECTED_WALLETS)
    root.add_argument(
        "--primary-slots",
        default="wallet-01,wallet-02",
        help="comma-separated slots that receive the larger target",
    )
    root.add_argument(
        "--primary-target-wei",
        type=int,
        default=DEFAULT_PRIMARY_TARGET_WEI,
    )
    root.add_argument(
        "--standard-target-wei",
        type=int,
        default=DEFAULT_STANDARD_TARGET_WEI,
    )
    root.add_argument(
        "--gas-price-wei",
        type=int,
        default=0,
        help="freeze the gas price from a reviewed plan for execution",
    )
    root.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    root.add_argument(
        "--audit",
        default="/var/lib/robinhood-launcher/managed-nft-wallet-funding.json",
    )
    root.add_argument("--execute", action="store_true")
    root.add_argument(
        "--confirmation",
        default="",
        help="execution requires FUND:<plan digest>",
    )
    return root


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hex_bytes(value: Any) -> str:
    result = value.hex()
    return result if result.startswith("0x") else "0x" + result


def _int_quantity(value: Any) -> int:
    return int(str(value), 16)


def _chunks(values: list[Any], size: int) -> Iterable[list[Any]]:
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]


def _batch(
    rpc: StickyRpcFailoverClient,
    calls: list[tuple[str, list[Any]]],
    *,
    size: int,
) -> list[Any]:
    result: list[Any] = []
    for chunk in _chunks(calls, size):
        result.extend(rpc.batch_call(chunk))
    return result


def _rpc_int(
    rpc: StickyRpcFailoverClient,
    method: str,
    params: list[Any] | None = None,
) -> int:
    return _int_quantity(rpc.call(method, params))


def _atomic_write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
    os.chmod(path, 0o600)


def _read_json_url(url: str) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json"},
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        value = json.load(response)
    if not isinstance(value, dict):
        raise ManagedFundingError(f"status endpoint returned a non-object: {url}")
    return value


def _require_launcher_quiet(status_url: str, mint_status_url: str) -> None:
    status = _read_json_url(status_url)
    runtime = status.get("runtime")
    if not isinstance(runtime, dict):
        raise ManagedFundingError("runtime status is missing")
    master = runtime.get("master") or {}
    sniper = runtime.get("sniper") or {}
    nft_mint = runtime.get("nft_mint") or {}
    wallet_groups = runtime.get("wallet_groups") or {}
    if master.get("enabled"):
        raise ManagedFundingError("master automation must be disabled")
    if int(master.get("broadcasts_in_flight", 0) or 0):
        raise ManagedFundingError("a master broadcast is still in flight")
    if sniper.get("armed") or sniper.get("preheating"):
        raise ManagedFundingError("sniper must be fully disarmed")
    if nft_mint.get("armed"):
        raise ManagedFundingError("NFT mint engine must be disarmed")
    if str(nft_mint.get("state", "")) not in {"", "idle"}:
        raise ManagedFundingError("NFT mint engine is not idle")
    if int(nft_mint.get("active_executions", 0) or 0):
        raise ManagedFundingError("an NFT mint execution is still active")
    if wallet_groups.get("operation_running"):
        raise ManagedFundingError("a wallet lifecycle operation is running")

    mint_status = _read_json_url(mint_status_url)
    mint = mint_status.get("mint") or {}
    if mint.get("armed") or str(mint.get("state", "")) not in {"", "idle"}:
        raise ManagedFundingError("mint status is not DISARM/idle")
    if int(mint.get("active_executions", 0) or 0):
        raise ManagedFundingError("mint status has an active execution")
    projects = mint.get("projects") or []
    project_values = projects.values() if isinstance(projects, dict) else projects
    for project in project_values:
        if not isinstance(project, dict):
            raise ManagedFundingError("mint project status is malformed")
        if project.get("armed") or int(project.get("active_executions", 0) or 0):
            raise ManagedFundingError("an NFT project is armed or executing")
    for order in mint_status.get("orders") or []:
        state = str(order.get("state") or order.get("status") or "").casefold()
        if state and state not in TERMINAL_ORDER_STATES:
            raise ManagedFundingError(f"non-terminal NFT order exists: {state}")


def _service_active(service_name: str) -> bool:
    completed = subprocess.run(
        ["systemctl", "is-active", "--quiet", service_name],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return completed.returncode == 0


def _require_service_inactive(service_name: str) -> None:
    if _service_active(service_name):
        raise ManagedFundingError(
            f"{service_name} must be stopped before execution"
        )


def _load_wallets(
    pool: WalletPool,
    *,
    expected_wallets: int,
) -> list[dict[str, Any]]:
    wallets = [item for item in pool.wallets() if item.get("enabled", True)]
    if len(wallets) != expected_wallets:
        raise ManagedFundingError(
            f"expected {expected_wallets} enabled wallets; found {len(wallets)}"
        )
    slots = [str(item.get("slot", "")) for item in wallets]
    addresses = [str(item.get("address", "")) for item in wallets]
    if any(not slot for slot in slots) or len(set(slots)) != len(slots):
        raise ManagedFundingError("wallet slots are missing or duplicated")
    if any(not is_address(address) for address in addresses):
        raise ManagedFundingError("registry contains an invalid wallet address")
    normalized = [address.casefold() for address in addresses]
    if len(set(normalized)) != len(normalized):
        raise ManagedFundingError("registry contains duplicate wallet addresses")
    return wallets


def _verify_wallet_keyfiles(
    pool: WalletPool,
    wallets: list[dict[str, Any]],
    password: str,
) -> None:
    for item in wallets:
        slot = str(item["slot"])
        expected_address = str(item["address"])
        try:
            encrypted = json.loads(
                pool.keyfile_path(slot).read_text(encoding="utf-8")
            )
            private_key = Account.decrypt(encrypted, password)
            account = Account.from_key(private_key)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ManagedFundingError(f"cannot validate keyfile for {slot}") from exc
        if account.address.casefold() != expected_address.casefold():
            raise ManagedFundingError(f"keyfile address mismatch for {slot}")


def _transit_account(settings: Any, pool: WalletPool) -> Any:
    if not settings.wallet_keystore_password:
        raise ManagedFundingError("wallet keystore password is not configured")
    if not settings.wallet_transit_address or not is_address(
        settings.wallet_transit_address
    ):
        raise ManagedFundingError("transit address is not configured or invalid")
    raw_path = settings.wallet_transit_keyfile
    if not raw_path:
        raise ManagedFundingError("transit keyfile is not configured")
    path = Path(raw_path)
    if not path.is_absolute():
        path = pool.path.parent / path
    try:
        encrypted = json.loads(path.read_text(encoding="utf-8"))
        private_key = Account.decrypt(
            encrypted,
            settings.wallet_keystore_password,
        )
        account = Account.from_key(private_key)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ManagedFundingError("cannot unlock transit wallet") from exc
    if account.address.casefold() != settings.wallet_transit_address.casefold():
        raise ManagedFundingError(
            "transit keyfile address does not match configuration"
        )
    return account


def _rpc_clients(settings: Any) -> StickyRpcFailoverClient:
    primary_url = str(settings.robinhood_http_url or "").strip()
    fallback_url = str(settings.robinhood_public_rpc_http_url or "").strip()
    if not primary_url:
        raise ManagedFundingError("paid dRPC HTTP URL is not configured")
    if not fallback_url:
        raise ManagedFundingError("official public HTTP RPC URL is not configured")
    return StickyRpcFailoverClient(
        HttpRpcClient(
            primary_url,
            timeout=settings.request_timeout_seconds,
            retries=0,
        ),
        HttpRpcClient(
            fallback_url,
            timeout=settings.request_timeout_seconds,
            retries=1,
        ),
        primary_label="drpc",
        fallback_label="official_public",
    )


def _target_for_slot(
    slot: str,
    *,
    primary_slots: set[str],
    primary_target_wei: int,
    standard_target_wei: int,
) -> int:
    return primary_target_wei if slot in primary_slots else standard_target_wei


def _build_plan(
    rpc: StickyRpcFailoverClient,
    settings: Any,
    pool: WalletPool,
    wallets: list[dict[str, Any]],
    account: Any,
    *,
    primary_slots: set[str],
    primary_target_wei: int,
    standard_target_wei: int,
    gas_price_override: int,
    batch_size: int,
) -> dict[str, Any]:
    chain_id = _rpc_int(rpc, "eth_chainId")
    if chain_id != ROBINHOOD_CHAIN_ID:
        raise ManagedFundingError(
            f"expected Robinhood chain {ROBINHOOD_CHAIN_ID}; got {chain_id}"
        )
    transit_address = to_checksum_address(account.address)
    if str(rpc.call("eth_getCode", [transit_address, "latest"]) or "0x") not in {
        "",
        "0x",
        "0x0",
    }:
        raise ManagedFundingError("transit source must be an EOA")

    addresses = [
        to_checksum_address(str(item["address"]))
        for item in wallets
    ]
    if transit_address.casefold() in {address.casefold() for address in addresses}:
        raise ManagedFundingError("transit wallet cannot also be a destination")
    codes = _batch(
        rpc,
        [("eth_getCode", [address, "latest"]) for address in addresses],
        size=batch_size,
    )
    for item, code in zip(wallets, codes, strict=True):
        if str(code or "0x") not in {"", "0x", "0x0"}:
            raise ManagedFundingError(
                f"destination is not an EOA: {item['slot']}"
            )

    balance_values = [
        _int_quantity(value)
        for value in _batch(
            rpc,
            [("eth_getBalance", [address, "pending"]) for address in addresses],
            size=batch_size,
        )
    ]
    pending_nonces = [
        _int_quantity(value)
        for value in _batch(
            rpc,
            [
                ("eth_getTransactionCount", [address, "pending"])
                for address in addresses
            ],
            size=batch_size,
        )
    ]
    latest_nonces = [
        _int_quantity(value)
        for value in _batch(
            rpc,
            [
                ("eth_getTransactionCount", [address, "latest"])
                for address in addresses
            ],
            size=batch_size,
        )
    ]
    pending_slots = [
        str(item["slot"])
        for item, pending, latest in zip(
            wallets,
            pending_nonces,
            latest_nonces,
            strict=True,
        )
        if pending != latest
    ]
    if pending_slots:
        raise ManagedFundingError(
            "managed wallets have pending transactions: "
            + ", ".join(pending_slots)
        )

    transit_pending_nonce = _rpc_int(
        rpc,
        "eth_getTransactionCount",
        [transit_address, "pending"],
    )
    transit_latest_nonce = _rpc_int(
        rpc,
        "eth_getTransactionCount",
        [transit_address, "latest"],
    )
    if transit_pending_nonce != transit_latest_nonce:
        raise ManagedFundingError("transit wallet has a pending transaction")
    transit_balance = _rpc_int(
        rpc,
        "eth_getBalance",
        [transit_address, "pending"],
    )

    network_gas_price = _rpc_int(rpc, "eth_gasPrice")
    gas_multiplier_bps = max(
        NATIVE_TRANSFER_GAS_PRICE_MIN_BPS,
        int(settings.gas_price_multiplier_bps),
    )
    calculated_gas_price = (
        network_gas_price * gas_multiplier_bps + 9_999
    ) // 10_000
    gas_price = gas_price_override or calculated_gas_price
    if gas_price <= 0:
        raise ManagedFundingError("gas price must be positive")

    deficits: list[dict[str, Any]] = []
    for item, address, balance in zip(
        wallets,
        addresses,
        balance_values,
        strict=True,
    ):
        slot = str(item["slot"])
        target = _target_for_slot(
            slot,
            primary_slots=primary_slots,
            primary_target_wei=primary_target_wei,
            standard_target_wei=standard_target_wei,
        )
        amount = max(0, target - balance)
        if amount:
            deficits.append(
                {
                    "slot": slot,
                    "address": address,
                    "balance_before_wei": balance,
                    "target_wei": target,
                    "value_wei": amount,
                }
            )

    estimates = [
        _int_quantity(value)
        for value in _batch(
            rpc,
            [
                (
                    "eth_estimateGas",
                    [
                        {
                            "from": transit_address,
                            "to": item["address"],
                            "value": hex_quantity(item["value_wei"]),
                            "data": "0x",
                        }
                    ],
                )
                for item in deficits
            ],
            size=batch_size,
        )
    ]
    multiplier_bps = int(settings.gas_limit_multiplier_bps)
    transfers: list[dict[str, Any]] = []
    for offset, (item, estimate) in enumerate(
        zip(deficits, estimates, strict=True)
    ):
        gas_limit = max(
            21_000,
            (max(21_000, estimate) * multiplier_bps + 9_999) // 10_000,
        )
        transfers.append(
            {
                **item,
                "nonce": transit_pending_nonce + offset,
                "estimated_gas": estimate,
                "gas_limit": gas_limit,
            }
        )

    principal_wei = sum(item["value_wei"] for item in transfers)
    maximum_fee_wei = sum(
        item["gas_limit"] * gas_price for item in transfers
    )
    required_wei = principal_wei + maximum_fee_wei
    if transit_balance < required_wei:
        raise ManagedFundingError(
            "transit balance is below principal plus maximum fees: "
            f"need {required_wei}, have {transit_balance}"
        )

    digest_payload = {
        "chain_id": chain_id,
        "transit_address": transit_address,
        "transit_start_nonce": transit_pending_nonce,
        "gas_price_wei": gas_price,
        "primary_slots": sorted(primary_slots),
        "primary_target_wei": primary_target_wei,
        "standard_target_wei": standard_target_wei,
        "transfers": [
            {
                key: item[key]
                for key in (
                    "slot",
                    "address",
                    "target_wei",
                    "value_wei",
                    "nonce",
                    "gas_limit",
                )
            }
            for item in transfers
        ],
    }
    serialized = json.dumps(
        digest_payload,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(serialized).hexdigest()
    return {
        "created_at": _utc_now(),
        "mode": "plan",
        "chain_id": chain_id,
        "rpc_route": rpc.route_status(),
        "transit_address": transit_address,
        "transit_balance_before_wei": transit_balance,
        "transit_start_nonce": transit_pending_nonce,
        "wallet_count": len(wallets),
        "transfer_count": len(transfers),
        "network_gas_price_wei": network_gas_price,
        "gas_price_multiplier_bps": gas_multiplier_bps,
        "calculated_gas_price_wei": calculated_gas_price,
        "gas_price_wei": gas_price,
        "principal_wei": principal_wei,
        "maximum_fee_wei": maximum_fee_wei,
        "required_wei": required_wei,
        "projected_transit_remainder_wei": transit_balance - required_wei,
        "primary_slots": sorted(primary_slots),
        "primary_target_wei": primary_target_wei,
        "standard_target_wei": standard_target_wei,
        "plan_digest": digest,
        "transfers": transfers,
        "transactions": [],
    }


def _find_submitted_transaction(
    rpc: StickyRpcFailoverClient,
    tx_hash: str,
    *,
    timeout_seconds: float = 5.0,
) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            if rpc.call("eth_getTransactionReceipt", [tx_hash]) is not None:
                return True
            if rpc.call("eth_getTransactionByHash", [tx_hash]) is not None:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _wait_for_receipt(
    rpc: StickyRpcFailoverClient,
    tx_hash: str,
    *,
    timeout_seconds: int = 90,
) -> dict[str, Any] | None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        value = rpc.call("eth_getTransactionReceipt", [tx_hash])
        if isinstance(value, dict):
            return value
        time.sleep(0.5)
    return None


def _execute_plan(
    rpc: StickyRpcFailoverClient,
    plan: dict[str, Any],
    account: Any,
    *,
    service_name: str,
    audit_path: Path,
) -> None:
    _require_service_inactive(service_name)
    plan["mode"] = "execute"
    plan["execution_started_at"] = _utc_now()
    _atomic_write(audit_path, plan)

    for transfer in plan["transfers"]:
        _require_service_inactive(service_name)
        expected_nonce = int(transfer["nonce"])
        live_nonce = _rpc_int(
            rpc,
            "eth_getTransactionCount",
            [plan["transit_address"], "pending"],
        )
        if live_nonce != expected_nonce:
            raise ManagedFundingError(
                f"transit nonce changed before {transfer['slot']}: "
                f"expected {expected_nonce}, got {live_nonce}"
            )
        transaction = {
            "chainId": int(plan["chain_id"]),
            "nonce": expected_nonce,
            "gasPrice": int(plan["gas_price_wei"]),
            "gas": int(transfer["gas_limit"]),
            "to": transfer["address"],
            "value": int(transfer["value_wei"]),
            "data": "0x",
        }
        signed = account.sign_transaction(transaction)
        raw = getattr(
            signed,
            "raw_transaction",
            getattr(signed, "rawTransaction", None),
        )
        if raw is None:
            raise ManagedFundingError("eth-account returned no raw transaction")
        expected_hash = _hex_bytes(signed.hash)
        row = {
            "slot": transfer["slot"],
            "value_wei": transfer["value_wei"],
            "nonce": expected_nonce,
            "tx_hash": expected_hash,
            "status": "prepared",
        }
        plan["transactions"].append(row)
        _atomic_write(audit_path, plan)
        try:
            returned_hash = rpc.send_raw_transaction(raw)
            if returned_hash.casefold() != expected_hash.casefold():
                raise ManagedFundingError(
                    "RPC returned a different transaction hash"
                )
        except Exception as exc:
            if not _find_submitted_transaction(rpc, expected_hash):
                row["status"] = "broadcast_uncertain"
                row["error_type"] = type(exc).__name__
                _atomic_write(audit_path, plan)
                raise ManagedFundingError(
                    f"broadcast outcome is uncertain for {transfer['slot']}; "
                    f"inspect {expected_hash} before any retry"
                ) from exc
        row["status"] = "broadcast"
        row["rpc_route"] = rpc.route_status()["active"]
        _atomic_write(audit_path, plan)
        receipt = _wait_for_receipt(rpc, expected_hash)
        if receipt is None:
            row["status"] = "receipt_timeout"
            _atomic_write(audit_path, plan)
            raise ManagedFundingError(
                f"receipt timed out for {transfer['slot']}: {expected_hash}"
            )
        status = _int_quantity(receipt.get("status", "0x0"))
        row.update(
            {
                "status": "confirmed" if status == 1 else "reverted",
                "block_number": _int_quantity(
                    receipt.get("blockNumber", "0x0")
                ),
                "gas_used": _int_quantity(receipt.get("gasUsed", "0x0")),
                "effective_gas_price_wei": _int_quantity(
                    receipt.get(
                        "effectiveGasPrice",
                        hex_quantity(plan["gas_price_wei"]),
                    )
                ),
            }
        )
        row["fee_wei"] = (
            row["gas_used"] * row["effective_gas_price_wei"]
        )
        _atomic_write(audit_path, plan)
        if status != 1:
            raise ManagedFundingError(
                f"native transfer reverted for {transfer['slot']}: {expected_hash}"
            )
        print(
            json.dumps(
                {
                    "confirmed": len(
                        [
                            item
                            for item in plan["transactions"]
                            if item["status"] == "confirmed"
                        ]
                    ),
                    "total": plan["transfer_count"],
                    "slot": transfer["slot"],
                    "tx_hash": expected_hash,
                },
                separators=(",", ":"),
            ),
            flush=True,
        )

    addresses = [item["address"] for item in plan["transfers"]]
    final_balances = [
        _int_quantity(value)
        for value in _batch(
            rpc,
            [("eth_getBalance", [address, "latest"]) for address in addresses],
            size=DEFAULT_BATCH_SIZE,
        )
    ]
    verification = []
    for transfer, balance in zip(
        plan["transfers"],
        final_balances,
        strict=True,
    ):
        verification.append(
            {
                "slot": transfer["slot"],
                "target_wei": transfer["target_wei"],
                "balance_wei": balance,
                "target_reached": balance >= transfer["target_wei"],
            }
        )
    if any(not item["target_reached"] for item in verification):
        raise ManagedFundingError("one or more wallet targets were not reached")
    plan["verification"] = verification
    plan["actual_fee_wei"] = sum(
        int(item.get("fee_wei", 0)) for item in plan["transactions"]
    )
    plan["confirmed_principal_wei"] = sum(
        int(item["value_wei"])
        for item in plan["transfers"]
    )
    plan["transit_balance_after_wei"] = _rpc_int(
        rpc,
        "eth_getBalance",
        [plan["transit_address"], "latest"],
    )
    plan["rpc_route_final"] = rpc.route_status()
    plan["completed_at"] = _utc_now()
    _atomic_write(audit_path, plan)


def _public_summary(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "mode": plan["mode"],
        "wallet_count": plan["wallet_count"],
        "transfer_count": plan["transfer_count"],
        "principal_wei": plan["principal_wei"],
        "maximum_fee_wei": plan["maximum_fee_wei"],
        "gas_price_wei": plan["gas_price_wei"],
        "transit_balance_before_wei": plan["transit_balance_before_wei"],
        "projected_transit_remainder_wei": plan[
            "projected_transit_remainder_wei"
        ],
        "plan_digest": plan["plan_digest"],
        "rpc_route": plan.get("rpc_route_final", plan["rpc_route"]),
        "confirmed": len(
            [
                item
                for item in plan["transactions"]
                if item["status"] == "confirmed"
            ]
        ),
        "actual_fee_wei": plan.get("actual_fee_wei"),
        "transit_balance_after_wei": plan.get("transit_balance_after_wei"),
        "completed_at": plan.get("completed_at"),
    }


def main() -> int:
    args = parser().parse_args()
    if args.expected_wallets <= 0:
        raise ManagedFundingError("expected wallet count must be positive")
    if args.primary_target_wei <= 0 or args.standard_target_wei <= 0:
        raise ManagedFundingError("wallet targets must be positive")
    if not 1 <= args.batch_size <= 3:
        raise ManagedFundingError("batch size must be between 1 and 3")
    primary_slots = {
        value.strip()
        for value in args.primary_slots.split(",")
        if value.strip()
    }
    if primary_slots != {"wallet-01", "wallet-02"}:
        raise ManagedFundingError(
            "this campaign requires exactly wallet-01 and wallet-02 as primary slots"
        )

    load_env_file(args.env_file)
    os.environ["HOTSPOT_WALLET_REGISTRY"] = args.registry
    settings = load_hotspot_settings(args.config)
    pool = WalletPool(args.registry)
    wallets = _load_wallets(
        pool,
        expected_wallets=args.expected_wallets,
    )
    missing_primary = primary_slots - {
        str(item["slot"]) for item in wallets
    }
    if missing_primary:
        raise ManagedFundingError(
            "primary slots are missing: " + ", ".join(sorted(missing_primary))
        )

    if args.execute:
        _require_service_inactive(args.service_name)
    else:
        if not _service_active(args.service_name):
            raise ManagedFundingError(
                f"{args.service_name} must be active for the DISARM preflight"
            )
        _require_launcher_quiet(args.status_url, args.mint_status_url)

    _verify_wallet_keyfiles(
        pool,
        wallets,
        settings.wallet_keystore_password,
    )
    account = _transit_account(settings, pool)
    rpc = _rpc_clients(settings)
    audit_path = Path(args.audit)
    try:
        plan = _build_plan(
            rpc,
            settings,
            pool,
            wallets,
            account,
            primary_slots=primary_slots,
            primary_target_wei=args.primary_target_wei,
            standard_target_wei=args.standard_target_wei,
            gas_price_override=args.gas_price_wei,
            batch_size=args.batch_size,
        )
        _atomic_write(audit_path, plan)
        if args.execute:
            required_confirmation = f"FUND:{plan['plan_digest']}"
            if args.confirmation != required_confirmation:
                raise ManagedFundingError(
                    "execution confirmation does not match the live plan digest"
                )
            _execute_plan(
                rpc,
                plan,
                account,
                service_name=args.service_name,
                audit_path=audit_path,
            )
        print(
            json.dumps(
                _public_summary(plan),
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        return 0
    finally:
        rpc.close()


if __name__ == "__main__":
    raise SystemExit(main())
