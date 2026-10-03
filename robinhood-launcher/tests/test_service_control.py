from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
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
                self.assertFalse(started.wait(0.1))
                self.assertFalse(service.trigger())
                self.assertFalse(service.state()["x_stream"]["enabled"])

                self.assertTrue(service.set_automation_enabled(True))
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
