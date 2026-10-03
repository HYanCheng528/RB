from __future__ import annotations

import unittest

from hotspot_radar.funding import (
    FundingError,
    WalletBalance,
    equalization_plan,
    pooled_equalization_plan,
)


class FundingPlanTests(unittest.TestCase):
    def test_equalizes_ten_empty_recipients_after_exact_gas(self) -> None:
        balances = [WalletBalance("wallet-01", "0x01", 1_000_009)]
        balances.extend(
            WalletBalance(f"wallet-{index:02d}", f"0x{index:02x}", 0)
            for index in range(2, 11)
        )
        plan = equalization_plan(
            balances,
            source_slot="wallet-01",
            source_nonce=7,
            chain_id=4663,
            gas_price_wei=1,
            gas_limit=25_000,
        )
        self.assertEqual(plan.target_balance_wei, 77_500)
        self.assertEqual(plan.expected_source_balance_wei, 77_509)
        self.assertEqual(plan.expected_total_fee_wei, 225_000)
        self.assertEqual(len(plan.transfers), 9)
        self.assertEqual(plan.transfers[0].nonce, 7)
        self.assertEqual(plan.transfers[-1].nonce, 15)

    def test_rejects_duplicate_addresses(self) -> None:
        with self.assertRaisesRegex(FundingError, "addresses must be unique"):
            equalization_plan(
                [
                    WalletBalance("wallet-01", "0x01", 100_000),
                    WalletBalance("wallet-02", "0x01", 0),
                ],
                source_slot="wallet-01",
                source_nonce=0,
                chain_id=4663,
                gas_price_wei=1,
            )

    def test_pooled_plan_equalizes_multiple_donors(self) -> None:
        balances = [
            WalletBalance("wallet-01", "0x01", 20_000),
            WalletBalance("wallet-02", "0x02", 100_000),
            WalletBalance("wallet-03", "0x03", 200_000),
            WalletBalance("wallet-04", "0x04", 1_000),
        ]
        plan = pooled_equalization_plan(
            balances,
            source_nonces={item.slot: index for index, item in enumerate(balances)},
            chain_id=4663,
            gas_price_wei=1,
            gas_limit=21_000,
        )

        self.assertEqual(plan.hub_slot, "wallet-03")
        self.assertEqual(len(plan.transfers), 3)
        self.assertEqual(plan.transfers[0].source_slot, "wallet-02")
        self.assertEqual(plan.transfers[0].destination_slot, "wallet-03")
        self.assertEqual(
            {item.balance_wei for item in plan.expected_final_balances},
            {64_500},
        )

    def test_pooled_plan_rejects_missing_nonce(self) -> None:
        with self.assertRaisesRegex(FundingError, "pending nonce"):
            pooled_equalization_plan(
                [
                    WalletBalance("wallet-01", "0x01", 100_000),
                    WalletBalance("wallet-02", "0x02", 0),
                ],
                source_nonces={"wallet-01": 0},
                chain_id=4663,
                gas_price_wei=1,
            )

    def test_pooled_plan_equalizes_twenty_wallets(self) -> None:
        balances = [WalletBalance("wallet-01", "0x01", 2_000_000)]
        balances.extend(
            WalletBalance(f"wallet-{index:02d}", f"0x{index:02x}", 0)
            for index in range(2, 21)
        )
        plan = pooled_equalization_plan(
            balances,
            source_nonces={item.slot: 0 for item in balances},
            chain_id=4663,
            gas_price_wei=1,
            gas_limit=21_000,
        )

        self.assertEqual(plan.target_balance_wei, 80_050)
        self.assertEqual(len(plan.transfers), 19)
        self.assertEqual(
            {item.balance_wei for item in plan.expected_final_balances},
            {80_050},
        )


if __name__ == "__main__":
    unittest.main()
