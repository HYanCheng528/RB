from __future__ import annotations

import unittest
from types import SimpleNamespace

from eth_account import Account

from hotspot_radar.portal import (
    FLAP_PORTAL_ADDRESS,
    decode_new_token_v6,
    encode_new_token_v6,
    reference_launch_params,
)
from hotspot_radar.publisher import InsufficientWalletFunds, PortalPublisher


class FakeRpc:
    def chain_id(self) -> int:
        return 4663

    def code(self, _address: str) -> str:
        return "0x01"

    def transaction_count(self, _address: str, _block: str) -> int:
        return 7

    def gas_price(self) -> int:
        return 50_000_000

    def estimate_gas(self, _transaction: dict[str, str]) -> int:
        return 500_000

    def balance(self, _address: str, _block: str) -> int:
        return 10**18

    def batch_call(self, calls):
        values = {
            "eth_chainId": hex(4663),
            "eth_getCode": "0x01",
            "eth_getTransactionCount": "0x7",
            "eth_gasPrice": hex(50_000_000),
            "eth_getBalance": hex(10**18),
        }
        return [values[method] for method, _params in calls]


class LowBalanceRpc(FakeRpc):
    def batch_call(self, calls):
        values = super().batch_call(calls)
        return [
            hex(1) if method == "eth_getBalance" else value
            for (method, _params), value in zip(calls, values)
        ]


class FakeWalletState:
    def __init__(self) -> None:
        self.updates: list[tuple[dict[str, int], int]] = []
        self.blocked: list[tuple[str, int, int]] = []

    def update_funding(self, balances, *, required_wei, now):
        self.updates.append((dict(balances), int(required_wei)))
        return {"blocked": 1, "recovered": 0}

    def mark_underfunded(self, slot, *, now, balance_wei, required_wei):
        self.blocked.append((slot, int(balance_wei), int(required_wei)))


class PortalPublisherTests(unittest.TestCase):
    def test_launch_and_initial_buy_are_built_as_one_transaction(self) -> None:
        account = Account.from_key("0x" + "11" * 32)
        quote_amount = 10_000_000_000_000
        params = reference_launch_params(
            name="One Transaction",
            symbol="ONETX",
            metadata_cid="bafkreitest",
            beneficiary=account.address,
            salt=bytes.fromhex("22" * 32),
            quote_amount_wei=quote_amount,
        )
        calldata = "0x" + encode_new_token_v6(params).hex()

        publisher = PortalPublisher.__new__(PortalPublisher)
        publisher.settings = SimpleNamespace(
            robinhood_chain_id=4663,
            flap_portal_address=FLAP_PORTAL_ADDRESS,
            initial_quote_wei=quote_amount,
            gas_price_multiplier_bps=11_000,
            gas_limit_multiplier_bps=12_000,
        )
        publisher.rpc = FakeRpc()
        publisher._preflight_complete = False
        publisher._account = lambda _slot, _address: account

        result = publisher.build_transaction(
            {
                "wallet_slot": "wallet-01",
                "wallet_address": account.address,
                "portal_address": FLAP_PORTAL_ADDRESS,
                "quote_amount_wei": quote_amount,
                "calldata": calldata,
            }
        )

        transaction = result["transaction"]
        decoded = decode_new_token_v6(transaction["data"])
        self.assertEqual(transaction["to"].lower(), FLAP_PORTAL_ADDRESS.lower())
        self.assertEqual(transaction["value"], quote_amount)
        self.assertEqual(decoded[7], transaction["value"])
        self.assertEqual(result["tx_hash"][:2], "0x")

    def test_prepare_funding_check_raises_a_structured_wallet_error(self) -> None:
        publisher = PortalPublisher.__new__(PortalPublisher)
        publisher.settings = SimpleNamespace(
            initial_quote_wei=10_000_000_000_000,
            gas_price_multiplier_bps=11_000,
            gas_limit_multiplier_bps=12_000,
            funding_estimated_gas_units=500_000,
        )
        publisher.rpc = LowBalanceRpc()
        publisher.wallets = FakeWalletState()

        with self.assertRaises(InsufficientWalletFunds) as caught:
            publisher.ensure_wallet_funded("wallet-01", "0x01")

        self.assertEqual(caught.exception.slot, "wallet-01")
        self.assertEqual(caught.exception.balance_wei, 1)
        self.assertGreater(caught.exception.required_wei, 1)
        self.assertEqual(publisher.wallets.updates[0][0], {"wallet-01": 1})


if __name__ == "__main__":
    unittest.main()
