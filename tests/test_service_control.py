from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hotspot_radar.config import HotspotSettings
from hotspot_radar.models import SocialPost
from hotspot_radar.publisher import InsufficientWalletFunds, PortalPublisher
from hotspot_radar.service import HotspotService, MasterSwitchError
from hotspot_radar.wallets import write_registry


class FakePortalPublisher(PortalPublisher):
    def __init__(self) -> None:
        self.preflight_calls = 0

    def preflight(self):
        self.preflight_calls += 1
        return {"chain_id": 4663, "wallets": 10}

    def state(self):
        return {"enabled": True, "mode": "portal", "detail": "test publisher"}

    def close(self) -> None:
        return None


class ServiceControlTests(unittest.TestCase):
    def test_start_readiness_cancels_stale_jobs_before_wallet_preflight(self) -> None:
        service = object.__new__(HotspotService)
        service.x_stream = SimpleNamespace(configured=True)
        service.publisher = FakePortalPublisher()
        service.settings = SimpleNamespace(
            queue_max_age_seconds=300,
            portal_copy_enabled=False,
        )
        order: list[str] = []
        service.store = SimpleNamespace(
            cancel_stale_launch_jobs=Mock(
                side_effect=lambda **_kwargs: order.append("cancel") or 2
            )
        )
        service._sync_wallet_activity = Mock(  # type: ignore[method-assign]
            side_effect=lambda: order.append("sync")
        )
        service.wallet_lifecycle = SimpleNamespace(
            prepare_active_group_for_start=Mock(
                side_effect=lambda: order.append("prepare")
            )
        )
        service._master_ready = False
        service._master_error = ""
        service._last_wallet_funding_refresh = 0

        with patch("hotspot_radar.service.time.time", return_value=1_000):
            ready = service._refresh_master_readiness(required=True)

        self.assertTrue(ready)
        self.assertEqual(order, ["cancel", "sync", "prepare"])
        service.store.cancel_stale_launch_jobs.assert_called_once_with(
            before=700,
            now=1_000,
            reason="launch queue expired while automation was stopped",
        )

    def test_wallet_publish_locks_are_scoped_by_address(self) -> None:
        service = object.__new__(HotspotService)
        service._wallet_publish_locks_guard = threading.Lock()
        service._wallet_publish_locks = {}

        first = service._wallet_publish_lock("0xABC")
        same = service._wallet_publish_lock("0xabc")
        other = service._wallet_publish_lock("0xDEF")

        self.assertIs(first, same)
        self.assertIsNot(first, other)

    def test_stop_sniper_holds_lifecycle_gate_through_broadcast_barrier(self) -> None:
        service = object.__new__(HotspotService)
        service._ingest_lock = threading.Lock()
        stop_entered = threading.Event()
        release_stop = threading.Event()
        lifecycle_acquired = threading.Event()
        stop_finished = threading.Event()

        def stop_sniper_engine() -> dict[str, bool]:
            stop_entered.set()
            self.assertTrue(release_stop.wait(2))
            return {"armed": False}

        service.sniper = SimpleNamespace(stop=stop_sniper_engine)
        service._stop_x_stream = Mock()  # type: ignore[method-assign]
        service._stop_twitterapi_io_stream = Mock()  # type: ignore[method-assign]
        service._start_twitterapi_io_cleanup = Mock()  # type: ignore[method-assign]

        def run_stop() -> None:
            service.stop_sniper()
            stop_finished.set()

        def run_lifecycle_gate() -> None:
            with service._ingest_lock:
                lifecycle_acquired.set()

        stop_thread = threading.Thread(target=run_stop)
        lifecycle_thread = threading.Thread(target=run_lifecycle_gate)
        stop_thread.start()
        self.assertTrue(stop_entered.wait(1))
        lifecycle_thread.start()
        self.assertFalse(lifecycle_acquired.wait(0.1))

        release_stop.set()
        self.assertTrue(stop_finished.wait(1))
        self.assertTrue(lifecycle_acquired.wait(1))
        stop_thread.join(1)
        lifecycle_thread.join(1)
        self.assertFalse(stop_thread.is_alive())
        self.assertFalse(lifecycle_thread.is_alive())

    def test_manual_only_sniper_profile_does_not_start_x_streams(self) -> None:
        service = object.__new__(HotspotService)
        service._ingest_lock = threading.Lock()
        service.wallet_lifecycle = SimpleNamespace(
            state=Mock(return_value={"operation": {"status": "idle"}})
        )
        service.sniper = SimpleNamespace(
            signal_sources=frozenset({"manual"}),
            start=Mock(return_value={"armed": True}),
            stop=Mock(return_value={"armed": False}),
        )
        service._start_x_stream = Mock()  # type: ignore[method-assign]
        service._start_twitterapi_io_stream = Mock()  # type: ignore[method-assign]
        service._trigger = SimpleNamespace(set=Mock())

        self.assertEqual(service.start_sniper(), {"armed": True})
        service._start_x_stream.assert_not_called()
        service._start_twitterapi_io_stream.assert_not_called()
        service._trigger.set.assert_called_once_with()

    def test_disabled_x_accounts_are_reported_as_disabled_even_if_stream_is_live(self) -> None:
        service = object.__new__(HotspotService)
        service.sniper = SimpleNamespace(
            status=Mock(
                return_value={
                    "accounts": [
                        {
                            "handle": "Alpha",
                            "enabled": False,
                            "configured": True,
                            "connected": True,
                        }
                    ]
                }
            )
        )
        service.x_stream = SimpleNamespace(
            connected=True,
            configured=True,
            last_error="",
        )
        service.twitterapi_io_stream = SimpleNamespace(
            connected=False,
            configured=True,
            last_error="",
        )
        service.store = SimpleNamespace(sniper_orders=Mock(return_value=[]))

        payload = service.sniper_status()

        account = payload["sniper"]["accounts"][0]
        self.assertFalse(account["configured"])
        self.assertFalse(account["connected"])
        self.assertEqual(account["source"], "disabled")

    def test_manual_group_sweep_stops_master_before_request(self) -> None:
        service = object.__new__(HotspotService)
        service.set_master_enabled = Mock(return_value=False)  # type: ignore[method-assign]
        lifecycle = SimpleNamespace(
            request_sweep=Mock(return_value={"accepted": True, "group_id": "group-0001"})
        )
        service.wallet_lifecycle = lifecycle

        result = service.sweep_wallet_group("group-0001")

        service.set_master_enabled.assert_called_once_with(False)
        lifecycle.request_sweep.assert_called_once_with("group-0001")
        self.assertFalse(result["master_enabled"])

    def test_manual_active_group_funding_keeps_master_off(self) -> None:
        service = object.__new__(HotspotService)
        service._control_lock = threading.RLock()
        service._ingest_lock = threading.Lock()
        service._automation_enabled = False
        service._broadcast_in_flight_count = 0
        service.sniper = SimpleNamespace(armed=False)
        service.wallet_lifecycle = SimpleNamespace(
            prepare_active_group_for_start=Mock(
                return_value={
                    "group_id": "group-0006",
                    "funded": True,
                    "transactions": 10,
                    "rotated": True,
                }
            )
        )
        service._sync_wallet_activity = Mock()  # type: ignore[method-assign]
        service._refresh_master_readiness = Mock(  # type: ignore[method-assign]
            return_value=True
        )

        result = service.fund_active_wallet_group()

        self.assertEqual(result["group_id"], "group-0006")
        self.assertEqual(result["transactions"], 10)
        self.assertFalse(result["master_enabled"])
        service.wallet_lifecycle.prepare_active_group_for_start.assert_called_once_with()
        service._sync_wallet_activity.assert_called_once_with()
        service._refresh_master_readiness.assert_called_once_with(
            prepare_wallets=False
        )

    def test_source_copy_deduplicates_by_source_token_not_shared_material(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            registry = Path(directory) / "wallets" / "registry.json"
            write_registry(
                registry,
                [
                    {
                        "slot": "wallet-01",
                        "address": "0x01",
                        "keyfile": "wallet-01.json",
                        "enabled": True,
                    }
                ],
            )
            settings = HotspotSettings(
                database_path=str(Path(directory) / "radar.db"),
                wallet_registry_path=str(registry),
                fast_accounts=(),
                watch_accounts=(),
                narrative_accounts=(),
                ecosystem_accounts=(),
                bankr_bot_accounts=(),
                bankr_queries=(),
                x_stream_discovery_queries=(),
            )
            service = HotspotService(settings)
            service._automation_enabled = True
            service.publisher = FakePortalPublisher()
            candidate = SimpleNamespace(
                candidate_id="portal-copy-a",
                state="ready",
                auto_action="launch",
                variant_plan=({"wallet_position": 1},),
                variant_policy={"wallet_count": 1},
            )
            service.store.has_bankr_reply_ca_launch = Mock(return_value=False)  # type: ignore[method-assign]
            service.store.recent_material_candidate = Mock(
                return_value={"candidate_id": "older-copy"}
            )  # type: ignore[method-assign]
            service.store.enqueue_variants = Mock(return_value=[{}])  # type: ignore[method-assign]
            try:
                for category in ("portal_copy", "pons_copy"):
                    service.store.candidate = Mock(
                        return_value={
                            "candidate_id": "portal-copy-a",
                            "state": "ready",
                            "category": category,
                            "canonical_post_id": "source-copy:0xsource",
                            "source_token_address": "0xsource",
                            "source_metadata_cid": "bafkreishared",
                        }
                    )  # type: ignore[method-assign]
                    result = service._auto_queue((candidate,), 1_000)
                    self.assertEqual(result["auto_jobs"], 1)
                service.store.recent_material_candidate.assert_not_called()
                self.assertEqual(service.store.enqueue_variants.call_count, 2)
            finally:
                service.stop()

    def test_underfunded_job_is_moved_to_another_available_wallet(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            registry = Path(directory) / "wallets" / "registry.json"
            write_registry(
                registry,
                [
                    {
                        "slot": "wallet-01",
                        "address": "0x01",
                        "keyfile": "wallet-01.json",
                        "enabled": True,
                    },
                    {
                        "slot": "wallet-02",
                        "address": "0x02",
                        "keyfile": "wallet-02.json",
                        "enabled": True,
                    },
                ],
            )
            settings = HotspotSettings(
                database_path=str(Path(directory) / "radar.db"),
                wallet_registry_path=str(registry),
                fast_accounts=(),
                watch_accounts=(),
                narrative_accounts=(),
                ecosystem_accounts=(),
                bankr_bot_accounts=(),
                bankr_queries=(),
                x_stream_discovery_queries=(),
            )
            service = HotspotService(settings)
            service.wallet_pool.mark_underfunded(
                "wallet-01",
                now=100,
                balance_wei=1,
                required_wei=10,
            )
            service.store.used_wallet_addresses = Mock(return_value=set())  # type: ignore[method-assign]
            service.store.reassign_launch_job = Mock()  # type: ignore[method-assign]
            service.store.defer_launch_job = Mock()  # type: ignore[method-assign]
            error = InsufficientWalletFunds("wallet-01", "0x01", 1, 10)
            try:
                self.assertTrue(
                    service._handle_underfunded_job(
                        {
                            "job_id": 7,
                            "candidate_id": "candidate",
                            "canonical_post_id": "source",
                        },
                        error,
                        101,
                    )
                )
                kwargs = service.store.reassign_launch_job.call_args.kwargs
                self.assertEqual(kwargs["wallet_slot"], "wallet-02")
                self.assertEqual(kwargs["wallet_address"], "0x02")
                service.store.defer_launch_job.assert_not_called()
            finally:
                service.stop()

    def test_service_heat_gate_counts_fresh_likes(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {"X_BEARER_TOKEN": "test-token", "TIKHUB_API_KEY": ""},
        ):
            settings = HotspotSettings(
                database_path=str(Path(directory) / "radar.db"),
                wallet_registry_path=str(Path(directory) / "missing.json"),
                fast_accounts=(),
                watch_accounts=(),
                narrative_accounts=(),
                ecosystem_accounts=(),
                bankr_queries=(),
            )
            service = HotspotService(settings)
            service.x_stream.lookup_post = lambda *_args, **_kwargs: SocialPost(  # type: ignore[method-assign]
                post_id="123",
                author="source",
                text="A meme called Heat",
                created_at=1_000,
                fetched_at=1_025,
                likes=10,
            )
            service.store.previous_heat_observation = Mock(return_value=None)  # type: ignore[method-assign]
            service.store.update_launch_job = Mock()  # type: ignore[method-assign]
            job = {
                "job_id": 1,
                "candidate_id": "candidate",
                "variant_index": 2,
                "heat_gate": "early",
                "source_posts": [
                    {
                        "post_id": "123",
                        "author": "source",
                        "created_at": 1_000,
                        "fetched_at": 1_005,
                        "likes": 1,
                        "reposts": 0,
                        "quotes": 0,
                    }
                ],
            }

            self.assertTrue(service._evaluate_heat_gate(job, 1_025))
            self.assertEqual(job["heat_decision"]["like_delta"], 9)
            service.stop()

    def test_service_heat_gate_accepts_cross_author_visual_spread(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {"X_BEARER_TOKEN": "test-token", "TIKHUB_API_KEY": ""},
        ):
            settings = HotspotSettings(
                database_path=str(Path(directory) / "radar.db"),
                wallet_registry_path=str(Path(directory) / "missing.json"),
                fast_accounts=(),
                watch_accounts=(),
                narrative_accounts=(),
                meme_accounts=(),
                ecosystem_accounts=(),
                bankr_queries=(),
            )
            service = HotspotService(settings)
            service.store.media_spread_authors = Mock(  # type: ignore[method-assign]
                return_value=("author_a", "author_b")
            )
            service.store.update_launch_job = Mock()  # type: ignore[method-assign]
            service.x_stream.lookup_post = Mock(  # type: ignore[method-assign]
                side_effect=AssertionError("X lookup should not run")
            )
            job = {
                "job_id": 1,
                "candidate_id": "candidate",
                "variant_index": 2,
                "heat_gate": "early",
                "media_fingerprint": "phash:1111111111111111",
                "source_posts": [
                    {
                        "post_id": "123",
                        "author": "author_a",
                        "created_at": 1_000,
                        "fetched_at": 1_005,
                    }
                ],
            }

            self.assertTrue(service._evaluate_heat_gate(job, 1_025))
            self.assertEqual(
                job["heat_decision"]["reason"],
                "cross_author_media_spread",
            )
            self.assertEqual(job["heat_decision"]["distinct_authors"], 2)
            service.stop()

    def test_service_heat_gate_looks_up_quoted_root_post(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {"X_BEARER_TOKEN": "test-token", "TIKHUB_API_KEY": ""},
        ):
            settings = HotspotSettings(
                database_path=str(Path(directory) / "radar.db"),
                wallet_registry_path=str(Path(directory) / "missing.json"),
                fast_accounts=(),
                watch_accounts=(),
                narrative_accounts=(),
                ecosystem_accounts=(),
                bankr_queries=(),
            )
            service = HotspotService(settings)
            looked_up: list[str] = []

            def lookup(post_id: str, *, fetched_at: int) -> SocialPost:
                looked_up.append(post_id)
                return SocialPost(
                    post_id=post_id,
                    author="original",
                    text="A meme called Root",
                    created_at=1_000,
                    fetched_at=fetched_at,
                    likes=4,
                )

            service.x_stream.lookup_post = lookup  # type: ignore[method-assign]
            service.store.previous_heat_observation = Mock(return_value=None)  # type: ignore[method-assign]
            service.store.update_launch_job = Mock()  # type: ignore[method-assign]
            job = {
                "job_id": 1,
                "candidate_id": "candidate",
                "variant_index": 2,
                "heat_gate": "early",
                "source_posts": [
                    {
                        "post_id": "200",
                        "author": "scout",
                        "created_at": 1_005,
                        "fetched_at": 1_005,
                        "event_type": "quote",
                        "referenced_post_id": "100",
                        "referenced_author": "original",
                        "referenced_created_at": 1_000,
                        "referenced_likes": 1,
                    }
                ],
            }

            self.assertTrue(service._evaluate_heat_gate(job, 1_025))
            self.assertEqual(looked_up, ["100"])
            self.assertEqual(job["heat_decision"]["like_delta"], 3)
            service.stop()

    def test_start_stop_controls_x_stream_and_collection_together(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {"X_BEARER_TOKEN": "test-token", "TIKHUB_API_KEY": ""},
        ):
            settings = HotspotSettings(
                database_path=str(Path(directory) / "radar.db"),
                wallet_registry_path=str(Path(directory) / "missing.json"),
                interval_seconds=60,
                x_stream_discovery_queries=("cats has:images",),
                fast_accounts=(),
                watch_accounts=(),
                narrative_accounts=(),
                ecosystem_accounts=(),
                bankr_queries=(),
            )
            service = HotspotService(settings)
            publisher = FakePortalPublisher()
            service.publisher = publisher
            service.wallet_lifecycle.prepare_active_group_for_start = Mock(
                return_value={"group_id": "group-0001", "funded": False, "transactions": 0}
            )  # type: ignore[method-assign]
            started = threading.Event()
            exited = threading.Event()

            def fake_stream(_on_post, stop: threading.Event) -> None:
                started.set()
                stop.wait(2)
                exited.set()

            service.x_stream.run = fake_stream  # type: ignore[method-assign]
            service.x_stream.close = lambda: None  # type: ignore[method-assign]
            try:
                service.start_background()
                service.wallet_lifecycle.prepare_active_group_for_start.assert_not_called()
                self.assertFalse(started.wait(0.1))
                self.assertFalse(service.trigger())
                self.assertFalse(service.state()["x_stream"]["enabled"])

                self.assertTrue(service.set_automation_enabled(True))
                service.wallet_lifecycle.prepare_active_group_for_start.assert_called_once_with()
                self.assertEqual(publisher.preflight_calls, 2)
                self.assertTrue(started.wait(1))
                self.assertTrue(service.state()["x_stream"]["thread_alive"])
                self.assertTrue(service.state()["master"]["enabled"])

                self.assertFalse(service.set_automation_enabled(False))
                self.assertTrue(exited.wait(1))
                self.assertFalse(service.state()["x_stream"]["connected"])
                self.assertFalse(service.state()["x_stream"]["thread_alive"])
                self.assertFalse(service.state()["master"]["enabled"])
            finally:
                service.stop()

    def test_master_switch_controls_both_social_streams(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {
                "X_BEARER_TOKEN": "test-token",
                "TWITTERAPI_IO_KEY": "test-third-party-key",
                "TIKHUB_API_KEY": "",
            },
        ):
            settings = HotspotSettings(
                database_path=str(Path(directory) / "radar.db"),
                wallet_registry_path=str(Path(directory) / "missing.json"),
                interval_seconds=60,
                fast_accounts=("priority",),
                watch_accounts=(),
                narrative_accounts=(),
                meme_accounts=(),
                ecosystem_accounts=(),
                bankr_bot_accounts=(),
                bankr_queries=(),
                twitterapi_io_bankr_queries=("cat filter:media",),
                discovery_queries=(),
                x_stream_discovery_queries=(),
                ecosystem_discovery_queries=(),
            )
            service = HotspotService(settings)
            service.publisher = FakePortalPublisher()
            service.wallet_lifecycle.prepare_active_group_for_start = Mock(
                return_value={
                    "group_id": "group-0001",
                    "funded": False,
                    "transactions": 0,
                }
            )  # type: ignore[method-assign]
            x_started = threading.Event()
            third_party_started = threading.Event()

            def fake_x(_on_post, stop: threading.Event) -> None:
                x_started.set()
                stop.wait(2)

            def fake_third_party(_on_post, stop: threading.Event) -> None:
                third_party_started.set()
                stop.wait(2)

            service.x_stream.run = fake_x  # type: ignore[method-assign]
            service.x_stream.close = lambda: None  # type: ignore[method-assign]
            service.twitterapi_io_stream.run = fake_third_party  # type: ignore[method-assign]
            service.twitterapi_io_stream.close = lambda: None  # type: ignore[method-assign]
            service.twitterapi_io_stream._rules_inactive_confirmed = True
            try:
                service.start_background()
                self.assertTrue(service.set_master_enabled(True))
                self.assertTrue(x_started.wait(1))
                self.assertTrue(third_party_started.wait(1))
                state = service.state()
                self.assertTrue(state["x_stream"]["thread_alive"])
                self.assertTrue(
                    state["twitterapi_io_stream"]["thread_alive"]
                )

                self.assertFalse(service.set_master_enabled(False))
                state = service.state()
                self.assertFalse(state["x_stream"]["thread_alive"])
                self.assertFalse(
                    state["twitterapi_io_stream"]["thread_alive"]
                )
            finally:
                service.stop()

    def test_disabled_service_deactivates_third_party_rules(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {
                "X_BEARER_TOKEN": "test-token",
                "TWITTERAPI_IO_KEY": "test-third-party-key",
                "TIKHUB_API_KEY": "",
            },
        ):
            settings = HotspotSettings(
                database_path=str(Path(directory) / "radar.db"),
                wallet_registry_path=str(Path(directory) / "missing.json"),
                fast_accounts=("priority",),
                watch_accounts=(),
                narrative_accounts=(),
                meme_accounts=(),
                ecosystem_accounts=(),
                bankr_bot_accounts=(),
                bankr_queries=(),
                twitterapi_io_bankr_queries=("cat filter:media",),
                discovery_queries=(),
                x_stream_discovery_queries=(),
                ecosystem_discovery_queries=(),
            )
            service = HotspotService(settings)
            cleaned = threading.Event()

            def fake_deactivate() -> None:
                service.twitterapi_io_stream._rules_inactive_confirmed = True
                cleaned.set()

            service.twitterapi_io_stream.deactivate_rules = fake_deactivate  # type: ignore[method-assign]
            try:
                service.start_background()
                self.assertTrue(cleaned.wait(1))
                self.assertTrue(
                    service.twitterapi_io_stream.state()[
                        "rules_inactive_confirmed"
                    ]
                )
                self.assertFalse(service.state()["master"]["enabled"])
            finally:
                service.stop()

    def test_start_is_atomic_when_live_publisher_is_not_ready(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {
                "X_BEARER_TOKEN": "test-token",
                "TIKHUB_API_KEY": "",
                "HOTSPOT_PUBLISH_MODE": "dry_run",
            },
        ):
            settings = HotspotSettings(
                database_path=str(Path(directory) / "radar.db"),
                wallet_registry_path=str(Path(directory) / "missing.json"),
                fast_accounts=(),
                watch_accounts=(),
                narrative_accounts=(),
                ecosystem_accounts=(),
                bankr_queries=(),
            )
            service = HotspotService(settings)
            try:
                with self.assertRaises(MasterSwitchError):
                    service.set_master_enabled(True)
                state = service.state()
                self.assertFalse(state["master"]["enabled"])
                self.assertFalse(state["x_stream"]["enabled"])
                self.assertIn("dry-run", state["master"]["error"])
            finally:
                service.stop()


if __name__ == "__main__":
    unittest.main()
