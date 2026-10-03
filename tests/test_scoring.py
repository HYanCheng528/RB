from __future__ import annotations

import unittest

from virtuals_radar.config import Thresholds
from virtuals_radar.scoring import score_token


def available_token(**overrides):
    token = {
        "status": "AVAILABLE",
        "observed_at": 1_000,
        "holders": 400,
        "holder_pct_24h": 20,
        "liquidity_usd": 100_000,
        "fdv_usd": 600_000,
        "top10_pct": 72,
        "age_minutes": 120,
        "volume_m5": 15_000,
        "volume_h1": 80_000,
        "volume_h24": 500_000,
        "buys_m5": 80,
        "sells_m5": 40,
        "price_change_m5": 8,
        "price_change_h1": 30,
        "dex_pair_address": "0xpair",
        "tax_status": "safe",
        "buy_tax_bps": 0,
        "sell_tax_bps": 0,
        "tax_checked_at": 1_000,
    }
    token.update(overrides)
    return token


class ScoringTests(unittest.TestCase):
    def setUp(self):
        self.thresholds = Thresholds()
        self.history = {
            "observed_at": 700,
            "holders": 350,
            "liquidity_usd": 98_000,
            "price_usd": 0.001,
        }

    def test_confirmation_uses_hard_facts_and_previous_stage(self):
        result = score_token(
            available_token(price_usd=0.0011),
            self.history,
            {"score": 99, "stage": "BUILDING"},
            self.thresholds,
        )
        self.assertEqual(result.stage, "CONFIRMED")
        self.assertEqual(result.score, 0)
        self.assertIn("STRONG_5M_BUY_FLOW", result.flags)
        self.assertTrue(result.history_ready)

    def test_warmup_does_not_confirm_on_api_growth_alone(self):
        result = score_token(
            available_token(), None, {"score": 99, "stage": "BUILDING"}, self.thresholds
        )
        self.assertEqual(result.stage, "WARMUP")
        self.assertFalse(result.history_ready)

    def test_constructive_retest_is_separate(self):
        result = score_token(
            available_token(price_change_m5=-3),
            self.history,
            {"score": 99, "stage": "OVERHEATED"},
            self.thresholds,
        )
        self.assertEqual(result.stage, "RETEST_WATCH")

    def test_fast_price_move_is_overheated(self):
        result = score_token(
            available_token(price_change_m5=42),
            self.history,
            {"stage": "BUILDING"},
            self.thresholds,
        )
        self.assertEqual(result.stage, "OVERHEATED")

    def test_thin_liquidity_is_blocked(self):
        result = score_token(
            available_token(liquidity_usd=8_000, fdv_usd=1_000_000),
            self.history,
            {"stage": "BUILDING"},
            self.thresholds,
        )
        self.assertEqual(result.stage, "RISK")
        self.assertTrue(any("流动性" in item for item in result.blockers))

    def test_undergrad_activity_is_not_called_an_entry(self):
        token = available_token(
            status="UNDERGRAD",
            holders=100,
            volume_h24=30_000,
            liquidity_usd=20_000,
            dex_pair_address="",
        )
        result = score_token(token, None, None, self.thresholds)
        self.assertEqual(result.stage, "GRADUATION_WATCH")
        self.assertEqual(result.score, 0)

    def test_undergrad_needs_independent_wallet_clusters_and_flow(self):
        token = available_token(
            status="UNDERGRAD",
            holders=100,
            volume_h24=50_000,
            liquidity_usd=20_000,
            dex_pair_address="",
            age_minutes=20,
            price_usd=0.000105,
            smart_clusters_buying_10m=2,
            smart_wallet_buys_10m=2,
            curve_buys_10m=10,
            curve_sells_10m=5,
        )
        history = {
            "observed_at": 700,
            "holders": 95,
            "liquidity_usd": 19_500,
            "price_usd": 0.0001,
        }
        result = score_token(token, history, None, self.thresholds)
        self.assertEqual(result.stage, "CURVE_SETUP")
        self.assertIn("SMART_WALLET_CONSENSUS", result.flags)
        self.assertEqual(result.score, 0)

    def test_undergrad_short_window_overheat_blocks_setup(self):
        token = available_token(
            status="UNDERGRAD",
            holders=100,
            volume_h24=50_000,
            liquidity_usd=20_000,
            age_minutes=20,
            price_usd=0.00014,
            smart_clusters_buying_10m=3,
            smart_wallet_buys_10m=4,
            curve_buys_10m=15,
            curve_sells_10m=5,
        )
        history = {
            "observed_at": 700,
            "holders": 95,
            "liquidity_usd": 19_500,
            "price_usd": 0.0001,
        }
        result = score_token(token, history, None, self.thresholds)
        self.assertEqual(result.stage, "CURVE_OVERHEATED")

    def test_round_trip_wallet_activity_is_not_bullish(self):
        token = available_token(
            status="UNDERGRAD",
            holders=100,
            volume_h24=50_000,
            liquidity_usd=20_000,
            age_minutes=20,
            smart_clusters_buying_10m=1,
            smart_clusters_selling_10m=1,
            smart_wallet_buys_10m=1,
            smart_wallet_sells_10m=1,
            curve_buys_10m=9,
            curve_sells_10m=3,
        )
        result = score_token(token, None, None, self.thresholds)
        self.assertEqual(result.stage, "GRADUATION_WATCH")

    def test_unknown_tax_is_a_hard_risk_not_a_missing_zero(self):
        result = score_token(
            available_token(tax_status="unknown", buy_tax_bps=None, sell_tax_bps=None),
            self.history,
            {"stage": "BUILDING"},
            self.thresholds,
        )
        self.assertEqual(result.stage, "RISK")
        self.assertIn("TAX_UNKNOWN", result.flags)

    def test_active_anti_sniper_is_a_hard_risk(self):
        result = score_token(
            available_token(tax_status="unsafe_anti_sniper"),
            self.history,
            {"stage": "BUILDING"},
            self.thresholds,
        )
        self.assertEqual(result.stage, "RISK")
        self.assertIn("ANTI_SNIPER_TAX_UNSAFE", result.flags)

    def test_high_known_tax_is_a_hard_risk(self):
        result = score_token(
            available_token(
                tax_status="taxed", buy_tax_bps=100, sell_tax_bps=1_000
            ),
            self.history,
            {"observed_at": 940, "holders": 397, "stage": "BUILDING"},
            self.thresholds,
        )
        self.assertEqual(result.stage, "RISK")
        self.assertIn("HIGH_TAX", result.flags)

    def test_low_known_tax_remains_visible_without_becoming_a_blocker(self):
        result = score_token(
            available_token(
                tax_status="taxed", buy_tax_bps=100, sell_tax_bps=999
            ),
            self.history,
            {"observed_at": 940, "holders": 397, "stage": "BUILDING"},
            self.thresholds,
        )
        self.assertNotEqual(result.stage, "RISK")
        self.assertIn("HAS_TOKEN_TAX", result.flags)

    def test_one_hundred_percent_tax_is_non_tradable(self):
        result = score_token(
            available_token(
                tax_status="taxed", buy_tax_bps=0, sell_tax_bps=10_000
            ),
            self.history,
            {"observed_at": 940, "holders": 397, "stage": "BUILDING"},
            self.thresholds,
        )
        self.assertEqual(result.stage, "RISK")
        self.assertIn("NON_TRADABLE_TAX", result.flags)

    def test_stale_safe_tax_is_downgraded_and_blocked(self):
        result = score_token(
            available_token(observed_at=2_000, tax_checked_at=1_000),
            self.history,
            {"observed_at": 1_940, "holders": 397, "stage": "BUILDING"},
            self.thresholds,
        )
        self.assertEqual(result.stage, "RISK")
        self.assertEqual(result.flags.count("TAX_STALE"), 1)
        self.assertEqual(result.metrics["checks"]["strong_5m_buy_flow"], True)

    def test_weak_indicators_cannot_compensate_for_missing_flow(self):
        result = score_token(
            available_token(buys_m5=4, sells_m5=3, volume_m5=200),
            self.history,
            {"score": 100, "stage": "BUILDING"},
            self.thresholds,
        )
        self.assertNotIn(result.stage, {"BUILDING", "CONFIRMED"})
        self.assertEqual(result.score, 0)

    def test_one_minute_holder_growth_can_confirm_without_five_minute_wait(self):
        result = score_token(
            available_token(holders=400),
            None,
            {"observed_at": 940, "holders": 397, "stage": "QUIET"},
            self.thresholds,
        )
        self.assertEqual(result.stage, "CONFIRMED")
        self.assertIn("HOLDER_GROWTH_1M", result.flags)
        self.assertIsNone(result.metrics["holders_delta_5m"])

    def test_stale_previous_snapshot_is_not_called_one_minute_growth(self):
        result = score_token(
            available_token(holders=500),
            None,
            {"observed_at": 700, "holders": 100, "stage": "BUILDING"},
            self.thresholds,
        )
        self.assertEqual(result.stage, "WARMUP")
        self.assertIsNone(result.metrics["holders_delta_1m"])


if __name__ == "__main__":
    unittest.main()
