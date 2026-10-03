from __future__ import annotations

import argparse
import json
import os
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from eth_utils import to_checksum_address

from .arc_catbat_sniper import (
    CHAIN_ID,
    USDC_ADDRESS,
    ZERO_ADDRESS,
    RpcPool,
    SniperError,
    State,
    _hex_data,
    _hex_int,
    _https_urls,
    _selector,
    encode_balance_of,
    load_wallet,
)


LIVE_CONFIRMATION = "SEND_ARC_USDC_IS_IRREVERSIBLE"
DEFAULT_RPC_URLS = (
    "https://rpc.blockdaemon.mainnet.arc.io,"
    "https://5042.rpc.thirdweb.com"
)


def _amount_raw(value: str) -> int:
    try:
        amount = Decimal(value)
    except InvalidOperation as error:
        raise SniperError("amount is invalid") from error
    raw = amount * Decimal(1_000_000)
    if amount <= 0 or raw != raw.to_integral_value():
        raise SniperError("amount must be positive with at most 6 decimals")
    return int(raw)


def _raw_transaction(signed: Any) -> bytes:
    value = getattr(
        signed,
        "raw_transaction",
        getattr(signed, "rawTransaction", None),
    )
    if value is None:
        raise SniperError("eth-account did not return raw transaction")
    return bytes(value)


def _encode_transfer(destination: str, amount_raw: int) -> str:
    from eth_abi import encode

    return _hex_data(
        _selector("transfer(address,uint256)")
        + encode(["address", "uint256"], [destination, amount_raw])
    )


def _wait_for_receipt(
    rpc: RpcPool, tx_hash: str, timeout_seconds: int
) -> dict[str, Any] | None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        for client in rpc.clients:
            try:
                receipt = client.call(
                    "eth_getTransactionReceipt", [tx_hash]
                )
            except Exception:
                continue
            if isinstance(receipt, dict):
                return receipt
        time.sleep(0.5)
    return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Send native USDC on Arc from an encrypted wallet slot"
    )
    parser.add_argument("--to", required=True)
    parser.add_argument("--amount-usdc", required=True)
    parser.add_argument("--wallet-slot", default="wallet-01")
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--allow-contract", action="store_true")
    parser.add_argument("--confirm", default="")
    parser.add_argument("--receipt-timeout", type=int, default=90)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    destination = to_checksum_address(args.to)
    if destination.lower() == ZERO_ADDRESS:
        raise SniperError("refusing zero-address destination")
    amount_raw = _amount_raw(args.amount_usdc)
    live = not args.check_only
    if live and args.confirm != LIVE_CONFIRMATION:
        raise SniperError(
            f"live transfer requires --confirm {LIVE_CONFIRMATION}"
        )

    registry = Path(
        os.getenv(
            "HOTSPOT_WALLET_REGISTRY",
            "/var/lib/robinhood-launcher/wallets/registry.json",
        )
    )
    sender, account = load_wallet(
        registry, args.wallet_slot, decrypt=live
    )
    if sender.lower() == destination.lower():
        raise SniperError("refusing self-transfer")

    rpc = RpcPool(
        _https_urls(os.getenv("ARC_CATBAT_RPC_URLS", DEFAULT_RPC_URLS)),
        3.0,
    )
    try:
        blocks = rpc.verify()
        calls = [
            ("eth_getTransactionCount", [sender, "pending"]),
            ("eth_gasPrice", []),
            ("eth_getBalance", [sender, "pending"]),
            ("eth_getBalance", [destination, "latest"]),
            ("eth_getCode", [destination, "latest"]),
            (
                "eth_call",
                [
                    {
                        "to": USDC_ADDRESS,
                        "data": encode_balance_of(sender),
                    },
                    "pending",
                ],
            ),
            (
                "eth_call",
                [
                    {
                        "to": USDC_ADDRESS,
                        "data": encode_balance_of(destination),
                    },
                    "latest",
                ],
            ),
            (
                "eth_call",
                [
                    {
                        "to": USDC_ADDRESS,
                        "data": _hex_data(_selector("decimals()")),
                    },
                    "latest",
                ],
            ),
        ]
        _client, values = rpc.first_batch(calls)
        nonce = _hex_int(values[0])
        gas_price = _hex_int(values[1])
        sender_before = _hex_int(values[2])
        recipient_before = _hex_int(values[3])
        destination_code = str(values[4] or "0x")
        sender_usdc_before = _hex_int(values[5])
        recipient_usdc_before = _hex_int(values[6])
        usdc_decimals = _hex_int(values[7])
        if usdc_decimals != 6:
            raise SniperError(
                f"Arc USDC decimals changed: expected 6, got {usdc_decimals}"
            )
        is_contract = destination_code not in {"", "0x", "0x0"}
        if is_contract and not args.allow_contract:
            raise SniperError(
                "destination has contract code; rerun with --allow-contract"
            )

        transfer_data = _encode_transfer(destination, amount_raw)
        estimate_call = {
            "from": sender,
            "to": USDC_ADDRESS,
            "value": "0x0",
            "data": transfer_data,
        }
        _client, estimate_values = rpc.first_batch(
            [("eth_estimateGas", [estimate_call])]
        )
        gas_estimate = _hex_int(estimate_values[0])
        gas_limit = max(21_000, (gas_estimate * 12 + 9) // 10)
        max_fee_per_gas = max(1, gas_price * 2)
        maximum_gas_raw = gas_limit * max_fee_per_gas
        native_amount_equivalent = amount_raw * 10**12
        if sender_usdc_before < amount_raw:
            raise SniperError("insufficient Arc USDC token balance")
        if sender_before < native_amount_equivalent + maximum_gas_raw:
            raise SniperError(
                "insufficient Arc USDC for amount plus maximum gas"
            )

        preflight = {
            "chain_id": CHAIN_ID,
            "rpc_blocks": blocks,
            "wallet_slot": args.wallet_slot,
            "sender": sender,
            "recipient": destination,
            "recipient_is_contract": is_contract,
            "token_contract": USDC_ADDRESS,
            "token_decimals": usdc_decimals,
            "amount_raw": amount_raw,
            "amount_usdc": str(Decimal(amount_raw) / Decimal(1_000_000)),
            "sender_native_balance_before_raw": sender_before,
            "recipient_native_balance_before_raw": recipient_before,
            "sender_usdc_balance_before_raw": sender_usdc_before,
            "recipient_usdc_balance_before_raw": recipient_usdc_before,
            "nonce": nonce,
            "gas_estimate": gas_estimate,
            "gas_limit": gas_limit,
            "max_fee_per_gas": max_fee_per_gas,
            "maximum_gas_raw": maximum_gas_raw,
        }
        if args.check_only:
            print(json.dumps(preflight, ensure_ascii=False, sort_keys=True))
            return 0
        if account is None:
            raise SniperError("wallet key is not loaded")

        transaction = {
            "chainId": CHAIN_ID,
            "nonce": nonce,
            "gas": gas_limit,
            "to": USDC_ADDRESS,
            "value": 0,
            "data": transfer_data,
            "type": 2,
            "maxFeePerGas": max_fee_per_gas,
            "maxPriorityFeePerGas": 0,
        }
        signed = account.sign_transaction(transaction)
        raw = _raw_transaction(signed)
        expected_hash = "0x" + bytes(signed.hash).hex()

        record_path = Path(
            os.getenv(
                "ARC_TRANSFER_RECORD_FILE",
                "/var/lib/catbat-arc-sniper/manual-transfer.json",
            )
        )
        record = State(record_path)
        record.data = {
            **preflight,
            "status": "signed",
            "tx_hash": expected_hash,
            "signed_at": time.time(),
        }
        record.save()

        rpc.broadcast(raw, expected_hash)
        record.data["status"] = "broadcast"
        record.data["broadcast_at"] = time.time()
        record.save()

        receipt = _wait_for_receipt(
            rpc, expected_hash, max(1, args.receipt_timeout)
        )
        if receipt is None:
            record.data["status"] = "receipt_timeout"
            record.save()
            print(json.dumps(record.data, ensure_ascii=False, sort_keys=True))
            return 2

        status = _hex_int(receipt.get("status"))
        _client, final_values = rpc.first_batch(
            [
                ("eth_getBalance", [sender, "latest"]),
                ("eth_getBalance", [destination, "latest"]),
                (
                    "eth_call",
                    [
                        {
                            "to": USDC_ADDRESS,
                            "data": encode_balance_of(sender),
                        },
                        "latest",
                    ],
                ),
                (
                    "eth_call",
                    [
                        {
                            "to": USDC_ADDRESS,
                            "data": encode_balance_of(destination),
                        },
                        "latest",
                    ],
                ),
            ]
        )
        record.data.update(
            {
                "status": "confirmed" if status == 1 else "reverted",
                "block_number": _hex_int(receipt.get("blockNumber")),
                "gas_used": _hex_int(receipt.get("gasUsed")),
                "effective_gas_price": _hex_int(
                    receipt.get("effectiveGasPrice")
                ),
                "sender_native_balance_after_raw": _hex_int(
                    final_values[0]
                ),
                "recipient_native_balance_after_raw": _hex_int(
                    final_values[1]
                ),
                "sender_usdc_balance_after_raw": _hex_int(final_values[2]),
                "recipient_usdc_balance_after_raw": _hex_int(
                    final_values[3]
                ),
                "confirmed_at": time.time(),
            }
        )
        record.save()
        print(json.dumps(record.data, ensure_ascii=False, sort_keys=True))
        return 0 if status == 1 else 1
    finally:
        rpc.close()


if __name__ == "__main__":
    raise SystemExit(main())
