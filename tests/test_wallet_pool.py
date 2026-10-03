from __future__ import annotations

import json
import random
import tempfile
import unittest
from pathlib import Path

from hotspot_radar.wallets import WalletPool, WalletPoolError, write_registry


class WalletPoolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "registry.json"
        self.wallets = [
            {
                "slot": f"wallet-{index:02d}",
                "address": f"0x{index:040x}",
                "keyfile": f"wallet-{index:02d}.json",
                "enabled": True,
                "pending": 0,
                "assignment_count": 0,
                "last_assigned_at": 0,
            }
            for index in range(1, 11)
        ]
        write_registry(self.path, self.wallets)
        self.pool = WalletPool(self.path)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_select_many_uses_distinct_wallets(self):
        selected = self.pool.select_many(7, 100)
        self.assertEqual(len(selected), 7)
        self.assertEqual(len({item.address for item in selected}), 7)

    def test_round_robin_prefers_unused_wallets(self):
        first = self.pool.select_many(3, 100)
        second = self.pool.select_many(3, 101)
        self.assertTrue(
            {item.slot for item in first}.isdisjoint(item.slot for item in second)
        )

    def test_random_cycle_uses_every_wallet_before_repeating(self):
        pool = WalletPool(self.path, rng=random.Random(8192))
        first_cycle = [pool.select(100 + index).slot for index in range(10)]
        second_cycle = [pool.select(200 + index).slot for index in range(10)]

        self.assertEqual(len(set(first_cycle)), 10)
        self.assertEqual(len(set(second_cycle)), 10)
        self.assertNotEqual(first_cycle, sorted(first_cycle))
        self.assertNotEqual(second_cycle, first_cycle)

    def test_random_cycle_ignores_historical_assignment_count_bias(self):
        registry = json.loads(self.path.read_text(encoding="utf-8"))
        registry["wallets"][0]["assignment_count"] = 500
        registry["wallets"][1]["assignment_count"] = 0
        self.path.write_text(json.dumps(registry), encoding="utf-8")
        pool = WalletPool(self.path, rng=random.Random(4096))

        selected = [pool.select(100 + index).slot for index in range(10)]

        self.assertEqual(len(set(selected)), 10)
        self.assertIn("wallet-01", selected)
        self.assertIn("wallet-02", selected)

    def test_random_cycle_is_persisted_across_pool_instances(self):
        first_pool = WalletPool(self.path, rng=random.Random(11))
        first = first_pool.select_many(4, 100)
        second_pool = WalletPool(self.path, rng=random.Random(12))
        second = second_pool.select_many(6, 101)

        self.assertTrue(
            {item.slot for item in first}.isdisjoint(item.slot for item in second)
        )

    def test_exclusions_remain_hard_constraints(self):
        selected = self.pool.select_many(
            8,
            100,
            exclude_slots={"wallet-01"},
            exclude_addresses={self.wallets[1]["address"]},
        )

        self.assertEqual(len({item.slot for item in selected}), 8)
        self.assertNotIn("wallet-01", {item.slot for item in selected})
        self.assertNotIn("wallet-02", {item.slot for item in selected})

    def test_registry_contains_no_private_key(self):
        serialized = json.dumps(json.loads(self.path.read_text(encoding="utf-8")))
        self.assertNotIn("private_key", serialized.lower())
        self.assertNotIn("ciphertext", serialized.lower())

    def test_empty_pool_is_an_explicit_error(self):
        empty = WalletPool(Path(self.temp.name) / "missing.json")
        with self.assertRaises(WalletPoolError):
            empty.select(100)

    def test_insufficient_pool_rejects_the_whole_cohort(self):
        with self.assertRaisesRegex(
            WalletPoolError,
            "needs 11 available funded wallets; found 10",
        ):
            self.pool.select_many(11, 100)
        self.assertTrue(
            all(item["assignment_count"] == 0 for item in self.pool.wallets())
        )

    def test_underfunded_wallet_is_skipped_until_balance_recovers(self):
        self.pool.mark_underfunded(
            "wallet-01",
            now=100,
            balance_wei=1,
            required_wei=10,
        )
        selected = self.pool.select_many(9, 101)
        self.assertNotIn("wallet-01", {item.slot for item in selected})
        self.assertEqual(self.pool.state()["funding_blocked"], 1)

        result = self.pool.update_funding(
            {"wallet-01": 20},
            required_wei=10,
            now=102,
        )
        self.assertEqual(result["recovered"], 1)
        self.assertEqual(self.pool.state()["available"], 10)


if __name__ == "__main__":
    unittest.main()
