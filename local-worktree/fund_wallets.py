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

from hotspot_radar.config import ROBINHOOD_CHAIN_ID, load_hotspot_settings
from hotspot_radar.funding import FundingError, WalletBalance, equalization_plan
from hotspot_radar.wallets import WalletPool
from hotspot_radar.wss_rpc import WssRpcClient, hex_quantity
from run_hotspot import load_env_file


EXECUTE_CONFIRMATION = "EQUALIZE_IMPORTED_WALLETS_ON_CHAIN_4663"


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        description="Equalize manually imported launch-wallet balances over WSS RPC"
    )
    root.add_argument("--config", default="hotspot_config.json")
    root.add_argument("--env-file", default=".secrets/hotspot.env")
    root.add_argument("--source", default="wallet-01")
    root.add_argument("--gas-multiplier-bps", type=int, default=12_000)
    root.add_argument("--execute", action="store_true")
    root.add_argument("--confirmation", default="")
    root.add_argument("--output", default="data/wallet_funding_last.json")
    return root


def _hex(value: Any) -> str:
    result = value.hex()
    return result if result.startswith("0x") else "0x" + result


def _write_audit(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
    os.chmod(path, 0o600)


def main() -> int:
    args = parser().parse_args()
    if not 10_000 <= args.gas_multiplier_bps <= 20_000:
        raise ValueError("gas multiplier must be between 10000 and 20000 bps")
    load_env_file(args.env_file)
    settings = load_hotspot_settings(args.config)
    if not settings.robinhood_wss_url:
        raise FundingError("ROBINHOOD_WSS_URL is missing")
    if not settings.wallet_keystore_password:
        raise FundingError("LAUNCH_KEYSTORE_PASSWORD is missing")

    pool = WalletPool(settings.wallet_registry_path)
    wallets = [item for item in pool.wallets() if item.get("enabled", True)]
    if len(wallets) < 2:
        raise FundingError(f"expected at least 2 enabled wallets; found {len(wallets)}")
    rpc = WssRpcClient(
        settings.robinhood_wss_url,
        timeout=settings.request_timeout_seconds,
    )
    output = Path(args.output)
    try:
        chain_id = rpc.chain_id()
        if chain_id != ROBINHOOD_CHAIN_ID:
            raise FundingError(
                f"expected Robinhood chain {ROBINHOOD_CHAIN_ID}; got {chain_id}"
            )
        balances = tuple(
            WalletBalance(
                slot=str(item["slot"]),
                address=to_checksum_address(str(item["address"])),
                balance_wei=rpc.balance(str(item["address"]), "pending"),
            )
            for item in wallets
        )
        source = next(
            (item for item in balances if item.slot == args.source),
            None,
        )
        if source is None:
            raise FundingError(f"source wallet does not exist: {args.source}")
        source_nonce = rpc.transaction_count(source.address, "pending")
        network_gas_price = rpc.gas_price()
        gas_price = (network_gas_price * args.gas_multiplier_bps + 9_999) // 10_000
        plan = equalization_plan(
            balances,
            source_slot=args.source,
            source_nonce=source_nonce,
            chain_id=chain_id,
            gas_price_wei=gas_price,
        )
        audit: dict[str, Any] = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "mode": "execute" if args.execute else "plan",
            "network_gas_price_wei": network_gas_price,
            "plan": plan.public_dict(),
            "transactions": [],
        }
        _write_audit(output, audit)
        print(json.dumps(audit, ensure_ascii=False, separators=(",", ":")))
        if not args.execute:
            return 0
        if args.confirmation != EXECUTE_CONFIRMATION:
            raise FundingError("execution confirmation is missing or incorrect")

        keyfile = pool.keyfile_path(args.source)
        decrypted = Account.decrypt(
            json.loads(keyfile.read_text(encoding="utf-8")),
            settings.wallet_keystore_password,
        )
        account = Account.from_key(decrypted)
        if account.address.lower() != source.address.lower():
            raise FundingError("decrypted source key does not match the registry")

        for transfer in plan.transfers:
            if rpc.code(transfer.address) not in {"", "0x", "0x0"}:
                raise FundingError(f"recipient is not an EOA: {transfer.slot}")
            transaction = {
                "chainId": chain_id,
                "nonce": transfer.nonce,
                "gasPrice": plan.gas_price_wei,
                "gas": plan.gas_limit,
                "to": transfer.address,
                "value": transfer.value_wei,
            }
            estimate = rpc.estimate_gas(
                {
                    "from": source.address,
                    "to": transfer.address,
                    "value": hex_quantity(transfer.value_wei),
                }
            )
            if estimate > plan.gas_limit:
                raise FundingError(
                    f"unexpected gas estimate for {transfer.slot}: {estimate}"
                )
            signed = account.sign_transaction(transaction)
            raw = getattr(
                signed,
                "raw_transaction",
                getattr(signed, "rawTransaction", None),
            )
            if raw is None:
                raise FundingError("eth-account returned no raw transaction")
            expected_hash = _hex(signed.hash)
            returned_hash = rpc.send_raw_transaction(raw)
            if returned_hash.lower() != expected_hash.lower():
                raise FundingError("RPC returned a different transaction hash")
            row = {
                "slot": transfer.slot,
                "address": transfer.address,
                "value_wei": transfer.value_wei,
                "nonce": transfer.nonce,
                "tx_hash": expected_hash,
                "status": "broadcasting",
            }
            audit["transactions"].append(row)
            _write_audit(output, audit)
            receipt = rpc.wait_for_receipt(expected_hash, timeout=90)
            if receipt is None:
                raise FundingError(f"receipt timeout: {expected_hash}")
            status = int(str(receipt.get("status", "0x0")), 16)
            row["status"] = "confirmed" if status == 1 else "reverted"
            row["block_number"] = int(str(receipt.get("blockNumber", "0x0")), 16)
            row["gas_used"] = int(str(receipt.get("gasUsed", "0x0")), 16)
            _write_audit(output, audit)
            if status != 1:
                raise FundingError(f"native transfer reverted: {expected_hash}")
            print(
                json.dumps(
                    {"confirmed": row},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                flush=True,
            )

        audit["completed_at"] = datetime.now(timezone.utc).isoformat()
        audit["final_balances"] = [
            {
                "slot": item.slot,
                "address": item.address,
                "balance_wei": rpc.balance(item.address, "latest"),
            }
            for item in balances
        ]
        audit["elapsed_seconds"] = max(
            0,
            int(time.time())
            - int(datetime.fromisoformat(audit["created_at"]).timestamp()),
        )
        _write_audit(output, audit)
        print(
            json.dumps(
                {"completed": True, "final_balances": audit["final_balances"]},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        return 0
    finally:
        rpc.close()


if __name__ == "__main__":
    raise SystemExit(main())
