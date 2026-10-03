from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from virtuals_radar.storage import RadarStore


def snapshot(project_id: int, stage: str, score: float, volume: float):
    return {
        "project_id": project_id,
        "observed_at": 1000,
        "name": f"Token {project_id}",
        "symbol": f"T{project_id}",
        "status": "AVAILABLE",
        "stage": stage,
        "score": score,
        "holders": 100,
        "liquidity_usd": 50_000,
        "fdv_usd": 200_000,
        "price_usd": 0.001,
        "volume_h24": volume,
        "volume_m5": volume,
        "age_minutes": 60,
    }


def wallet_event(
    wallet: str,
    cluster: str,
    side: str,
    tx_hash: str,
    block: int,
):
    return {
        "wallet": wallet,
        "cluster": cluster,
        "style": "sniper",
        "side": side,
        "stage": "curve",
        "block": block,
        "log_index": 3,
        "tx_hash": tx_hash,
        "token_amount_raw": "123000000000000000000",
    }


class StorageTests(unittest.TestCase):
    def test_prune_has_observed_time_index(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RadarStore(str(Path(directory) / "radar.db"))
            indexes = {
                row["name"]
                for row in store._connect().execute("PRAGMA index_list('snapshots')")
            }
            self.assertIn("idx_snapshots_time", indexes)
            plan = store._connect().execute(
                "EXPLAIN QUERY PLAN DELETE FROM snapshots WHERE observed_at < ?",
                (1_000,),
            ).fetchall()
            self.assertTrue(
                any("idx_snapshots_time" in row["detail"] for row in plan),
                [row["detail"] for row in plan],
            )
            store.close()

    def test_limit_is_applied_after_signal_sorting(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RadarStore(str(Path(directory) / "radar.db"))
            items = [
                snapshot(1, "DISCOVERED", 0, 1_000_000),
                snapshot(2, "CONFIRMED", 80, 10_000),
            ]
            items[1]["smart_wallet_events_10m"] = [
                wallet_event(
                    "0x" + "44" * 20,
                    "0x" + "44" * 20,
                    "buy",
                    "0xpriority",
                    10,
                )
            ]
            store.save_run(1000, 1, items, {"ok": True, "block": 1}, [], {1: None, 2: None})
            result = store.latest_tokens(1)
            self.assertEqual(result[0]["project_id"], 2)
            self.assertEqual(result[0]["score"], 0)
            store.close()

    def test_smart_wallet_ledger_is_deduplicated_and_never_pruned(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RadarStore(str(Path(directory) / "radar.db"))
            item = snapshot(7, "CURVE_SETUP", 88, 30_000)
            item.update(
                {
                    "status": "UNDERGRAD",
                    "token_address": "0x" + "99" * 20,
                    "smart_wallet_events_10m": [
                        wallet_event(
                            "0x" + "11" * 20,
                            "0x" + "aa" * 20,
                            "buy",
                            "0xaaa",
                            100,
                        ),
                        wallet_event(
                            "0x" + "22" * 20,
                            "0x" + "aa" * 20,
                            "buy",
                            "0xbbb",
                            101,
                        ),
                        wallet_event(
                            "0x" + "11" * 20,
                            "0x" + "aa" * 20,
                            "sell",
                            "0xccc",
                            102,
                        ),
                    ],
                }
            )
            item["smart_wallet_events_10m"][0]["block_timestamp"] = 900
            item["smart_wallet_events_10m"][1]["block_timestamp"] = 950
            item["smart_wallet_events_10m"][2]["block_timestamp"] = 1_000
            store.save_run(1_000, 1, [item], {"ok": True, "block": 102}, [], {7: None})
            store.save_run(1_060, 1, [item], {"ok": True, "block": 103}, [], {7: item})

            summary = store.smart_wallet_summary(7)
            self.assertTrue(summary["smart_wallet_ever_bought"])
            self.assertEqual(summary["smart_wallet_buyers_all"], 2)
            self.assertEqual(summary["last_smart_wallet_buy_at"], 950)
            self.assertEqual(summary["smart_wallet_clusters_all"], 1)
            self.assertEqual(summary["smart_wallet_buy_count_all"], 2)
            self.assertEqual(summary["smart_wallet_sell_count_all"], 1)
            self.assertEqual(summary["last_smart_wallet_trade"]["side"], "sell")

            first_page = store.smart_wallet_trades(7, limit=2)
            self.assertEqual(first_page["pagination"]["total"], 3)
            self.assertTrue(first_page["pagination"]["has_more"])
            second_page = store.smart_wallet_trades(7, limit=2, offset=2)
            self.assertEqual(len(second_page["trades"]), 1)

            store.prune(1)
            retained = store.latest_tokens()
            self.assertEqual(len(retained), 1)
            self.assertEqual(retained[0]["project_id"], 7)
            self.assertEqual(store.smart_wallet_trades(7)["pagination"]["total"], 3)
            store.close()

    def test_uncapped_feed_persists_more_than_twenty_trades(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RadarStore(str(Path(directory) / "radar.db"))
            item = snapshot(8, "CURVE_ACTIVE", 0, 1_000)
            events = [
                wallet_event(
                    "0x" + "55" * 20,
                    "0x" + "55" * 20,
                    "buy",
                    f"0x{index:064x}",
                    100 + index,
                )
                for index in range(25)
            ]
            item["smart_wallet_events_10m"] = events[:20]
            item["smart_wallet_trade_events_all"] = events
            store.save_run(2_000, 1, [item], {"ok": True, "block": 200}, [], {8: None})
            self.assertEqual(store.smart_wallet_trades(8)["pagination"]["total"], 25)
            self.assertNotIn("smart_wallet_trade_events_all", store.latest_snapshot(8))
            store.close()

    def test_wallet_cursor_advances_only_with_successful_save_transaction(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RadarStore(str(Path(directory) / "radar.db"))
            item = snapshot(10, "QUIET", 0, 100)
            store.save_run(
                1_000,
                1,
                [item],
                {"ok": True, "block": 123},
                [],
                {10: None},
                wallet_last_scanned_block=123,
            )
            self.assertEqual(store.wallet_last_scanned_block(), 123)
            broken = dict(item)
            broken.pop("name")
            with self.assertRaises(KeyError):
                store.save_run(
                    1_060,
                    1,
                    [broken],
                    {"ok": True, "block": 456},
                    [],
                    {10: item},
                    wallet_last_scanned_block=456,
                )
            self.assertEqual(store.wallet_last_scanned_block(), 123)
            store.close()

    def test_permanent_catalog_allows_first_trade_after_snapshot_prune(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RadarStore(str(Path(directory) / "radar.db"))
            item = snapshot(11, "DISCOVERED", 0, 100)
            item.update(
                {
                    "token_address": "0x" + "66" * 20,
                    "pre_token": "0x" + "77" * 20,
                    "curve_pair": "0x" + "88" * 20,
                    "lp_address": "0x" + "99" * 20,
                }
            )
            store.save_run(1_000, 1, [item], {"ok": True, "block": 1}, [], {11: None})
            store.prune(1)
            self.assertIsNone(store.latest_snapshot(11))
            catalog = {entry["id"]: entry for entry in store.wallet_project_catalog()}
            self.assertIn(11, catalog)
            self.assertEqual(catalog[11]["preToken"], item["pre_token"])

            trade_batch = {
                "project_id": 11,
                "name": item["name"],
                "symbol": item["symbol"],
                "token_address": item["pre_token"],
                "smart_wallet_trade_events_all": [
                    wallet_event(
                        "0x" + "aa" * 20,
                        "0x" + "aa" * 20,
                        "buy",
                        "0xfirstafterprune",
                        500,
                    )
                ],
            }
            store.save_run(
                2_000,
                1,
                [],
                {"ok": True, "block": 500},
                [],
                {},
                wallet_last_scanned_block=500,
                wallet_trade_snapshots=[trade_batch],
            )
            self.assertEqual(store.smart_wallet_trades(11)["pagination"]["total"], 1)
            entry = next(
                token for token in store.latest_tokens(100) if token["project_id"] == 11
            )
            self.assertTrue(entry["smart_wallet_ever_bought"])
            self.assertEqual(entry["stage"], "SMART_WALLET_HISTORY")
            store.close()

    def test_legacy_snapshot_events_are_backfilled_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.db"
            connection = sqlite3.connect(path)
            connection.execute(
                """
                CREATE TABLE snapshots (
                    project_id INTEGER NOT NULL,
                    observed_at INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    score REAL NOT NULL,
                    holders INTEGER NOT NULL,
                    liquidity_usd REAL NOT NULL,
                    fdv_usd REAL NOT NULL,
                    price_usd REAL NOT NULL,
                    raw_json TEXT NOT NULL,
                    PRIMARY KEY (project_id, observed_at)
                )
                """
            )
            item = snapshot(9, "CURVE_SETUP", 77, 10_000)
            item["smart_wallet_events_10m"] = [
                wallet_event(
                    "0x" + "33" * 20,
                    "0x" + "33" * 20,
                    "buy",
                    "0xlegacy",
                    55,
                )
            ]
            connection.execute(
                "INSERT INTO snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    9,
                    1_000,
                    item["name"],
                    item["symbol"],
                    item["status"],
                    item["stage"],
                    item["score"],
                    item["holders"],
                    item["liquidity_usd"],
                    item["fdv_usd"],
                    item["price_usd"],
                    json.dumps(item, separators=(",", ":")),
                ),
            )
            connection.commit()
            connection.close()

            store = RadarStore(str(path))
            self.assertEqual(store.smart_wallet_trades(9)["pagination"]["total"], 1)
            self.assertEqual(store.latest_tokens()[0]["score"], 0)
            store.close()
            reopened = RadarStore(str(path))
            self.assertEqual(reopened.smart_wallet_trades(9)["pagination"]["total"], 1)
            reopened.close()


if __name__ == "__main__":
    unittest.main()
