from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable

from .config import HotspotSettings
from .detector import HotspotDetector
from .heat import HeatObservation, HeatPolicy
from .http import SourceError
from .material import MaterialProcessor
from .models import SocialPost, Trend
from .portal_copy import BlockscoutError, PortalCopyMonitor, candidate_from_creation
from .publisher import (
    InsufficientWalletFunds,
    PortalPublisher,
    PublisherError,
    publisher_from_settings,
)
from .storage import HotspotStore
from .tikhub import TikHubClient, TikHubError, load_fixture
from .variants import VariantPolicy
from .wallets import WalletPool, WalletPoolError
from .wallet_lifecycle import WalletLifecycleError, WalletLifecycleManager
from .wss_rpc import WssRpcError
from .xstream import XFilteredStream, source_channel_for


class MasterSwitchError(RuntimeError):
    pass


class HotspotService:
    def __init__(
        self,
        settings: HotspotSettings,
        fixture_path: str | None = None,
        fixture_rebase: bool = False,
    ) -> None:
        self.settings = settings
        self.store = HotspotStore(settings.database_path)
        self.tikhub = TikHubClient(
            settings.tikhub_api_key,
            settings.tikhub_api_base,
            settings.request_timeout_seconds,
        )
        self.x_stream = XFilteredStream(
            settings.x_bearer_token,
            settings.x_api_base,
            settings.x_stream_rule_specs(),
            settings.request_timeout_seconds,
            settings.account_channels(),
        )
        self._last_wallet_activity_sync = 0
        self.wallet_pool = WalletPool(
            settings.wallet_registry_path,
            group_size=settings.wallet_group_size,
            launch_limit=settings.wallet_launch_limit,
        )
        self._sync_wallet_activity(initialize_baseline=True)
        self.publisher = publisher_from_settings(settings)
        self.detector = HotspotDetector(
            settings.rules,
            settings.fast_accounts,
            settings.watch_accounts,
            material_processor=MaterialProcessor(
                editorial_accounts=settings.editorial_accounts,
                bankr_bot_accounts=settings.bankr_bot_accounts,
            ),
            variant_policy=VariantPolicy(
                settings.heat,
                settings.always_three_accounts,
            ),
        )
        self.heat_policy = HeatPolicy(settings.heat)
        self.fixture_path = Path(fixture_path) if fixture_path else None
        self.fixture_rebase = fixture_rebase
        self._trends: list[Trend] = []
        self._last_trend_fetch = 0
        self._last_account_fetch = 0
        self._last_discovery_fetch = 0
        runtime = self.store.runtime()
        self.portal_copy = PortalCopyMonitor(
            wss_url=settings.robinhood_wss_url,
            blockscout_url=settings.portal_copy_blockscout_url,
            rpc_url=settings.portal_copy_public_rpc_url,
            portal_address=settings.flap_portal_address,
            chain_id=settings.robinhood_chain_id,
            cursor_block=int(runtime.get("portal_copy_cursor_block", 0) or 0),
            max_age_seconds=settings.portal_copy_max_age_seconds,
            max_backfill_blocks=settings.portal_copy_max_backfill_blocks,
            excluded_creators=self.wallet_pool.state().get("addresses", []),
            timeout=settings.request_timeout_seconds,
        )
        self._automation_enabled = bool(runtime.get("automation_enabled", False))
        self._automation_error = ""
        self._master_ready = False
        self._master_error = ""
        self._publisher_error = ""
        self._portal_copy_error = ""
        self._portal_copy_queued = 0
        self._automation_queued = 0
        self._last_wallet_funding_refresh = 0
        self._last_stale_queue_cleanup = 0
        self._source_lag_p50: int | None = None
        self._source_lag_p95: int | None = None
        self._last_run: dict[str, Any] = {}
        self._stop = threading.Event()
        self._x_stop = threading.Event()
        self._portal_copy_stop = threading.Event()
        self._trigger = threading.Event()
        self._thread: threading.Thread | None = None
        self._x_thread: threading.Thread | None = None
        self._portal_copy_thread: threading.Thread | None = None
        self._publisher_thread: threading.Thread | None = None
        self._control_lock = threading.RLock()
        self._broadcast_gate = threading.Lock()
        self._broadcast_in_flight = False
        self._run_lock = threading.Lock()
        self._ingest_lock = threading.Lock()
        self.wallet_lifecycle = WalletLifecycleManager(
            settings,
            self.wallet_pool,
            self.store,
            master_enabled=lambda: self._automation_enabled,
            wake_publisher=self._resume_ready_candidates,
        )

    def _fixture(self, now: int) -> tuple[list[SocialPost], list[Trend]]:
        if self.fixture_path is None:
            return [], []
        posts, trends = load_fixture(self.fixture_path)
        if not self.fixture_rebase or not posts:
            return posts, trends
        offset = now - max(post.created_at for post in posts) - 10
        return [
            replace(
                post,
                created_at=post.created_at + offset,
                fetched_at=now,
            )
            for post in posts
        ], trends

    def _due_queries(self, now: int) -> list[str]:
        queries: list[str] = []
        if now - self._last_account_fetch >= self.settings.account_poll_seconds:
            queries.append(self.settings.account_query())
            self._last_account_fetch = now
        if now - self._last_discovery_fetch >= self.settings.discovery_poll_seconds:
            queries.extend(self.settings.discovery_queries)
            self._last_discovery_fetch = now
        return queries

    def _live_posts(self, now: int) -> tuple[list[SocialPost], list[str]]:
        if self.x_stream.connected:
            return [], []
        if not self.settings.tikhub_api_key:
            if (
                self.fixture_path is not None
                or self.x_stream.configured
            ):
                return [], []
            return [], ["no live source configured: set X_BEARER_TOKEN or TIKHUB_API_KEY"]
        queries = self._due_queries(now)
        if not queries:
            return [], []
        posts: dict[str, SocialPost] = {}
        errors: list[str] = []
        with ThreadPoolExecutor(max_workers=min(4, len(queries))) as executor:
            futures = {
                executor.submit(self.tikhub.search, query): query for query in queries
            }
            for future in as_completed(futures):
                query = futures[future]
                try:
                    for post in future.result():
                        posts[post.post_id] = post
                except (TikHubError, SourceError) as exc:
                    errors.append(f"search {query[:60]}: {exc}")
        channels = self.settings.account_channels()
        classified = [
            replace(
                post,
                source_channel=source_channel_for(
                    post.author,
                    post.text,
                    post.mentions,
                    post.matched_rule_tags,
                    channels,
                ),
            )
            for post in posts.values()
        ]
        return classified, errors

    def _live_trends(self, now: int) -> tuple[list[Trend], list[str]]:
        if now - self._last_trend_fetch < self.settings.trend_interval_seconds:
            return self._trends, []
        if not self.settings.tikhub_api_key:
            return self._trends, []
        trends: dict[tuple[str, str], Trend] = {}
        errors: list[str] = []
        for country in self.settings.trend_countries:
            try:
                for trend in self.tikhub.trending(country):
                    trends[(trend.country, trend.name.lower())] = trend
            except (TikHubError, SourceError) as exc:
                errors.append(f"trending {country}: {exc}")
        if trends:
            self._trends = list(trends.values())
            self._last_trend_fetch = now
        return self._trends, errors

    def _ingest(
        self,
        posts: Iterable[SocialPost],
        trends: Iterable[Trend],
        now: int,
    ) -> dict[str, int]:
        channels = self.settings.account_channels()
        classified_posts = (
            replace(
                post,
                source_channel=source_channel_for(
                    post.author,
                    post.text,
                    post.mentions,
                    post.matched_rule_tags,
                    channels,
                ),
            )
            if post.source_channel == "discovery"
            else post
            for post in posts
        )
        posts_by_id = {post.post_id: post for post in classified_posts}
        lags = sorted(
            max(0, post.fetched_at - post.created_at)
            for post in posts_by_id.values()
            if post.created_at > 0
        )
        if lags:
            self._source_lag_p50 = lags[int((len(lags) - 1) * 0.50)]
            self._source_lag_p95 = lags[int((len(lags) - 1) * 0.95)]
        with self._ingest_lock:
            updated_posts = self.store.upsert_posts(
                posts_by_id.values(), self.settings.rules
            )
            recent = self.store.recent_posts(
                now - self.settings.rules.freshness_seconds,
                limit=600,
            )
            candidates = self.detector.detect(recent, trends, now)
            self.store.upsert_candidates(candidates)
            automation = self._auto_queue(candidates, now)
            retention = self.settings.rules.candidate_retention_hours * 3_600
            self.store.prune(now - retention)
        return {
            "fetched_posts": len(posts_by_id),
            "updated_posts": len(updated_posts),
            "recent_posts": len(recent),
            "candidates": len(candidates),
            "ready": sum(item.state == "ready" for item in candidates),
            **automation,
            "source_lag_p50_seconds": self._source_lag_p50,
            "source_lag_p95_seconds": self._source_lag_p95,
        }

    def _auto_queue(
        self,
        candidates: Iterable[Any],
        now: int,
    ) -> dict[str, int]:
        if not self._automation_enabled:
            return {
                "auto_jobs": 0,
                "auto_candidates": 0,
                "auto_duplicates": 0,
            }
        self._sync_wallet_activity()
        jobs = 0
        queued_candidates = 0
        duplicate_candidates = 0
        mode = str(self.publisher.state().get("mode", "dry_run"))
        self._automation_error = ""
        for candidate in candidates:
            if candidate.state != "ready" or candidate.auto_action != "launch":
                continue
            stored = self.store.candidate(candidate.candidate_id)
            if not stored or stored.get("state") != "ready":
                continue
            canonical_post_id = str(stored.get("canonical_post_id", ""))
            if self.store.has_bankr_reply_ca_launch(canonical_post_id):
                self.store.reject(candidate.candidate_id, now)
                duplicate_candidates += 1
                continue
            is_portal_copy = (
                str(stored.get("category", "")).lower() == "portal_copy"
                and bool(stored.get("source_token_address"))
            )
            if not is_portal_copy:
                duplicate = self.store.recent_material_candidate(
                    stored,
                    since=now - 300,
                )
                if duplicate:
                    self.store.reject(candidate.candidate_id, now)
                    duplicate_candidates += 1
                    continue
            planned_wallets = max(
                (
                    int(item.get("wallet_position", item.get("index", 1)))
                    for item in (candidate.variant_plan or ())
                ),
                default=1,
            )
            requested = max(
                planned_wallets,
                int((candidate.variant_policy or {}).get("wallet_count", 1)),
            )
            try:
                assignments = self.wallet_pool.select_many(requested, now)
            except WalletPoolError as exc:
                self._automation_error = str(exc)
                continue
            try:
                proposals = self.store.enqueue_variants(
                    candidate.candidate_id,
                    now,
                    assignments=tuple(
                        (item.slot, item.address) for item in assignments
                    ),
                    publisher_mode=mode,
                )
            except (KeyError, ValueError) as exc:
                self.wallet_pool.release_assignments(
                    item.slot for item in assignments
                )
                self._automation_error = str(exc)
                continue
            assigned_slots = {str(item.get("wallet_slot", "")) for item in proposals}
            self.wallet_pool.release_assignments(
                item.slot for item in assignments if item.slot not in assigned_slots
            )
            jobs += len(proposals)
            queued_candidates += 1
        self._automation_queued += jobs
        return {
            "auto_jobs": jobs,
            "auto_candidates": queued_candidates,
            "auto_duplicates": duplicate_candidates,
        }

    def _on_stream_post(self, post: SocialPost) -> None:
        if not self._automation_enabled:
            return
        now = int(time.time())
        self._ingest((post,), self._trends, now)
        self._trigger.set()

    def _resume_ready_candidates(self) -> None:
        self._trigger.set()
        if not self._automation_enabled:
            return
        now = int(time.time())
        rows = self.store.candidates(
            "ready",
            500,
            since=now - self.settings.queue_max_age_seconds,
        )
        candidates = [
            SimpleNamespace(
                candidate_id=str(item.get("candidate_id", "")),
                state=str(item.get("state", "")),
                auto_action=str(item.get("auto_action", "")),
                variant_plan=tuple(item.get("variant_plan", ())),
                variant_policy=dict(item.get("variant_policy") or {}),
            )
            for item in rows
            if item.get("candidate_id")
        ]
        if candidates:
            with self._ingest_lock:
                self._auto_queue(candidates, now)

    def run_once(self) -> dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            return {"ok": False, "error": "collection already running"}
        started = time.monotonic()
        now = int(time.time())
        errors: list[str] = []
        try:
            fixture_posts, fixture_trends = self._fixture(now)
            live_posts, source_errors = self._live_posts(now)
            errors.extend(source_errors)
            trends, trend_errors = self._live_trends(now)
            errors.extend(trend_errors)
            if fixture_trends:
                trends = fixture_trends
                self._trends = trends
            counts = self._ingest(
                (*live_posts, *fixture_posts), trends, now
            )
            result = {
                "ok": True,
                **counts,
                "trends": len(trends),
                "errors": errors,
                "duration_ms": round((time.monotonic() - started) * 1_000),
                "finished_at": int(time.time()),
            }
            self._last_run = result
            self.store.set_runtime("last_run", result)
            return result
        except Exception as exc:
            result = {
                "ok": False,
                "error": str(exc),
                "errors": errors,
                "duration_ms": round((time.monotonic() - started) * 1_000),
                "finished_at": int(time.time()),
            }
            self._last_run = result
            self.store.set_runtime("last_run", result)
            return result
        finally:
            self._run_lock.release()

    def trigger(self) -> bool:
        if not self._automation_enabled:
            return False
        idle = not self._run_lock.locked()
        self._trigger.set()
        return idle

    def _loop(self) -> None:
        try:
            while not self._stop.is_set():
                if not self._automation_enabled:
                    self._trigger.wait(0.5)
                    self._trigger.clear()
                    continue
                self._start_x_stream()
                self.run_once()
                self._trigger.wait(self.settings.interval_seconds)
                self._trigger.clear()
        finally:
            self.store.close()

    def _run_x_stream(self) -> None:
        try:
            self.x_stream.run(self._on_stream_post, self._x_stop)
        finally:
            self.store.close()

    def _start_x_stream(self) -> None:
        with self._control_lock:
            if (
                not self._automation_enabled
                or self._stop.is_set()
                or not self.x_stream.configured
                or (self._x_thread and self._x_thread.is_alive())
            ):
                return
            self._x_stop.clear()
            self._x_thread = threading.Thread(
                target=self._run_x_stream,
                name="hotspot-x-stream",
                daemon=True,
            )
            self._x_thread.start()

    def _stop_x_stream(self) -> None:
        with self._control_lock:
            thread = self._x_thread
            self._x_stop.set()
            self.x_stream.close()
        if thread and thread is not threading.current_thread():
            thread.join(timeout=5)
        with self._control_lock:
            if self._x_thread is thread:
                self._x_thread = None

    def _run_portal_copy(self) -> None:
        try:
            while not self._stop.is_set() and not self._portal_copy_stop.is_set():
                if not self._automation_enabled:
                    self._portal_copy_stop.wait(0.5)
                    continue
                failed = False
                try:
                    now = int(time.time())
                    creations = self.portal_copy.poll(now=now)
                    self.store.set_runtime(
                        "portal_copy_cursor_block",
                        self.portal_copy.cursor_block,
                    )
                    if creations:
                        candidates = [
                            candidate_from_creation(item, fetched_at=now)
                            for item in creations
                        ]
                        with self._ingest_lock:
                            self.store.upsert_candidates(candidates)
                            queued = self._auto_queue(candidates, now)
                        self._portal_copy_queued += int(queued["auto_jobs"])
                    self._portal_copy_error = ""
                except (
                    BlockscoutError,
                    WssRpcError,
                    ValueError,
                    TypeError,
                ) as exc:
                    failed = True
                    self._portal_copy_error = str(exc)
                    self.portal_copy.last_error = str(exc)
                wait_seconds = (
                    1.0
                    if self.portal_copy.uses_wss and failed
                    else (
                        0.0
                        if self.portal_copy.uses_wss
                        else max(
                            0.2,
                            float(self.settings.portal_copy_poll_seconds),
                        )
                    )
                )
                if wait_seconds:
                    self._portal_copy_stop.wait(wait_seconds)
        finally:
            self.portal_copy.disconnect()
            self.store.close()

    def _start_portal_copy(self) -> None:
        with self._control_lock:
            if (
                not self.settings.portal_copy_enabled
                or not self._automation_enabled
                or self._stop.is_set()
                or (
                    self._portal_copy_thread
                    and self._portal_copy_thread.is_alive()
                )
            ):
                return
            self._portal_copy_stop.clear()
            self._portal_copy_thread = threading.Thread(
                target=self._run_portal_copy,
                name="hotspot-portal-copy",
                daemon=True,
            )
            self._portal_copy_thread.start()

    def _stop_portal_copy(self) -> None:
        with self._control_lock:
            thread = self._portal_copy_thread
            self._portal_copy_stop.set()
        self.portal_copy.disconnect()
        if thread and thread is not threading.current_thread():
            thread.join(timeout=self.settings.request_timeout_seconds + 5)
        with self._control_lock:
            if self._portal_copy_thread is thread:
                self._portal_copy_thread = None

    def _reconcile_broadcast(self, now: int) -> bool:
        if not isinstance(self.publisher, PortalPublisher):
            return False
        job = self.store.launch_job_with_status("broadcasting")
        if job is None:
            return False
        try:
            state = self.publisher.reconcile(job)
            if state == "confirmed":
                proposal = dict(job)
                proposal["receipt_status"] = "confirmed"
                proposal["confirmed_at"] = now
                self._complete_launch_job(
                    job,
                    proposal=proposal,
                    now=now,
                )
            elif state == "reverted":
                self.store.retry_or_fail_launch_job(
                    job,
                    now=now,
                    error="Flap Portal transaction reverted",
                    max_attempts=int(job.get("attempt_count", 1)),
                )
            elif state == "missing" and now - int(job.get("updated_at", 0)) >= 15:
                if not self._begin_broadcast():
                    return True
                try:
                    proposal = self.publisher.broadcast(job)
                finally:
                    self._end_broadcast()
                if proposal.get("receipt_status") == "confirmed":
                    self._complete_launch_job(
                        job,
                        proposal=proposal,
                        now=int(time.time()),
                    )
                else:
                    self.store.update_launch_job(
                        int(job["job_id"]),
                        status="broadcasting",
                        proposal=proposal,
                        now=int(time.time()),
                    )
        except (PublisherError, WssRpcError, KeyError, ValueError) as exc:
            self._publisher_error = str(exc)
        return True

    def _begin_broadcast(self) -> bool:
        with self._broadcast_gate:
            if not self._automation_enabled:
                return False
            self._broadcast_in_flight = True
            return True

    def _sync_wallet_activity(self, *, initialize_baseline: bool = False) -> None:
        confirmed = self.store.wallet_launch_counts()
        if initialize_baseline:
            self.wallet_pool.initialize_activity_baselines(confirmed)
        self.wallet_pool.sync_activity(
            confirmed,
            self.store.wallet_pending_counts(),
        )
        self._last_wallet_activity_sync = int(time.time())

    def _complete_launch_job(
        self,
        job: dict[str, Any],
        *,
        proposal: dict[str, Any],
        now: int,
    ) -> None:
        self.store.complete_launch_job(job, proposal=proposal, now=now)
        self._sync_wallet_activity()

    def _refresh_wallet_funding_if_due(self, now: int) -> None:
        if (
            now - self._last_wallet_funding_refresh
            < self.settings.funding_refresh_seconds
        ):
            return
        self.wallet_lifecycle.trigger_refresh()
        self._last_wallet_funding_refresh = now

    def _handle_underfunded_job(
        self,
        job: dict[str, Any],
        error: InsufficientWalletFunds,
        now: int,
    ) -> bool:
        canonical_post_id = str(
            job.get("canonical_post_id") or job.get("candidate_id", "")
        )
        used_addresses = self.store.used_wallet_addresses(
            canonical_post_id,
            exclude_job_id=int(job["job_id"]),
        )
        try:
            replacement = self.wallet_pool.select_many(
                1,
                now,
                exclude_addresses=used_addresses,
            )[0]
        except WalletPoolError:
            self.store.defer_launch_job(
                job,
                now=now,
                delay_seconds=self.settings.funding_refresh_seconds,
                error=str(error),
            )
            return False
        self.store.reassign_launch_job(
            int(job["job_id"]),
            wallet_slot=replacement.slot,
            wallet_address=replacement.address,
            now=now,
            error=f"reassigned after {error.slot} became underfunded",
        )
        return True

    def _end_broadcast(self) -> None:
        with self._broadcast_gate:
            self._broadcast_in_flight = False

    @staticmethod
    def _initial_heat_observation(job: dict[str, Any]) -> HeatObservation:
        source_posts = [
            item
            for item in job.get("source_posts", [])
            if isinstance(item, dict) and item.get("post_id")
        ]
        if not source_posts:
            raise ValueError("launch proposal has no X source post")
        return HeatObservation.from_mapping(source_posts[0])

    def _evaluate_heat_gate(
        self,
        job: dict[str, Any],
        now: int,
    ) -> bool:
        stage = str(job.get("heat_gate", ""))
        if not stage:
            return True
        initial = self._initial_heat_observation(job)
        current_post = self.x_stream.lookup_post(initial.post_id, fetched_at=now)
        current = HeatObservation.from_post(current_post)
        previous_payload = self.store.previous_heat_observation(
            str(job["candidate_id"]),
            int(job["variant_index"]),
        )
        previous = (
            HeatObservation.from_mapping(previous_payload)
            if previous_payload
            else initial
        )
        decision = self.heat_policy.decide(
            stage,
            current,
            previous,
        )
        job["heat_observation"] = current.public_dict()
        job["heat_decision"] = decision.public_dict()
        self.store.update_launch_job(
            int(job["job_id"]),
            status="preparing",
            proposal=job,
            now=now,
        )
        return decision.passed

    def _publish_loop(self) -> None:
        self.store.recover_stale_launch_jobs(int(time.time()) - 300)
        while not self._stop.is_set():
            if not self._automation_enabled or not isinstance(
                self.publisher, PortalPublisher
            ):
                self._stop.wait(0.5)
                continue
            now = int(time.time())
            if now != self._last_wallet_activity_sync:
                self._sync_wallet_activity()
            if now - self._last_stale_queue_cleanup >= 30:
                self.store.cancel_stale_launch_jobs(
                    before=now - self.settings.queue_max_age_seconds,
                    now=now,
                    reason="launch queue expired before broadcast",
                )
                self._last_stale_queue_cleanup = now
            self._refresh_wallet_funding_if_due(now)
            if self._reconcile_broadcast(now):
                self._stop.wait(0.5)
                continue
            job = self.store.claim_due_launch_job(now)
            if job is None:
                self._stop.wait(0.5)
                continue
            broadcasting = False
            try:
                if job.get("heat_gate"):
                    try:
                        heat_passed = self._evaluate_heat_gate(job, int(time.time()))
                    except SourceError as exc:
                        if int(job.get("attempt_count", 1)) < 3:
                            self.store.defer_launch_job(
                                job,
                                now=int(time.time()),
                                delay_seconds=5,
                                error=f"X heat lookup retry: {exc}",
                            )
                        else:
                            self.store.cancel_launch_jobs_from(
                                str(job["candidate_id"]),
                                int(job["variant_index"]),
                                now=int(time.time()),
                                reason=f"X heat lookup unavailable: {exc}",
                            )
                        continue
                    if not heat_passed:
                        decision = job.get("heat_decision", {})
                        self.store.cancel_launch_jobs_from(
                            str(job["candidate_id"]),
                            int(job["variant_index"]),
                            now=int(time.time()),
                            reason=str(
                                decision.get("reason", "heat gate rejected")
                            ),
                        )
                        continue
                proposal = self.publisher.prepare(job)
                self.store.update_launch_job(
                    int(job["job_id"]),
                    status="prepared",
                    proposal=proposal,
                    now=int(time.time()),
                )
                proposal = self.publisher.build_transaction(proposal)
                if not self._begin_broadcast():
                    self.store.pause_launch_job(
                        job,
                        proposal=proposal,
                        now=int(time.time()),
                    )
                    continue
                try:
                    self.store.update_launch_job(
                        int(job["job_id"]),
                        status="broadcasting",
                        proposal=proposal,
                        now=int(time.time()),
                    )
                    broadcasting = True
                    proposal = self.publisher.broadcast(proposal)
                finally:
                    self._end_broadcast()
                if proposal.get("receipt_status") == "confirmed":
                    self._complete_launch_job(
                        job,
                        proposal=proposal,
                        now=int(time.time()),
                    )
                else:
                    self.store.update_launch_job(
                        int(job["job_id"]),
                        status="broadcasting",
                        proposal=proposal,
                        now=int(time.time()),
                    )
                self._publisher_error = ""
            except InsufficientWalletFunds as exc:
                self._publisher_error = str(exc)
                if not broadcasting and self._handle_underfunded_job(
                    job,
                    exc,
                    int(time.time()),
                ):
                    self._publisher_error = ""
            except (PublisherError, WssRpcError, KeyError, ValueError) as exc:
                self._publisher_error = str(exc)
                if not broadcasting:
                    status = self.store.retry_or_fail_launch_job(
                        job,
                        now=int(time.time()),
                        error=str(exc),
                    )
                    if status == "failed":
                        self.store.cancel_launch_jobs_from(
                            str(job["candidate_id"]),
                            int(job["variant_index"]) + 1,
                            now=int(time.time()),
                            reason="earlier version failed",
                        )
            except Exception as exc:
                self._publisher_error = f"unexpected publisher error: {exc}"
                if not broadcasting:
                    status = self.store.retry_or_fail_launch_job(
                        job,
                        now=int(time.time()),
                        error=self._publisher_error,
                    )
                    if status == "failed":
                        self.store.cancel_launch_jobs_from(
                            str(job["candidate_id"]),
                            int(job["variant_index"]) + 1,
                            now=int(time.time()),
                            reason="earlier version failed",
                        )

    def _run_publisher(self) -> None:
        try:
            self._publish_loop()
        finally:
            self.store.close()

    def start_background(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._refresh_master_readiness(prepare_wallets=self._automation_enabled)
        if self._automation_enabled and not self._master_ready:
            self._automation_enabled = False
            self.store.set_runtime("automation_enabled", False)
        self._stop.clear()
        self.wallet_lifecycle.start()
        if isinstance(self.publisher, PortalPublisher):
            self._publisher_thread = threading.Thread(
                target=self._run_publisher,
                name="hotspot-portal-publisher",
                daemon=True,
            )
            self._publisher_thread.start()
        self._thread = threading.Thread(
            target=self._loop,
            name="hotspot-radar",
            daemon=True,
        )
        self._thread.start()
        self._start_x_stream()
        self._start_portal_copy()

    def stop(self) -> None:
        self._stop.set()
        self._trigger.set()
        self._stop_x_stream()
        self._stop_portal_copy()
        if self._thread:
            self._thread.join(timeout=self.settings.request_timeout_seconds * 4 + 5)
        if self._publisher_thread:
            self._publisher_thread.join(
                timeout=self.settings.request_timeout_seconds * 4 + 5
            )
        self.wallet_lifecycle.close()
        self.publisher.close()
        self.portal_copy.close()
        self.store.close()

    def _refresh_master_readiness(
        self,
        *,
        required: bool = False,
        prepare_wallets: bool = True,
    ) -> bool:
        try:
            if not self.x_stream.configured:
                raise MasterSwitchError("X 实时流尚未配置")
            if not isinstance(self.publisher, PortalPublisher):
                detail = str(
                    self.publisher.state().get("detail", "链上发布器尚未配置")
                )
                raise MasterSwitchError(detail)
            if prepare_wallets:
                self.wallet_lifecycle.prepare_active_group_for_start()
            self.publisher.preflight()
            if self.settings.portal_copy_enabled:
                self.portal_copy.preflight()
            self._last_wallet_funding_refresh = int(time.time())
        except (
            MasterSwitchError,
            PublisherError,
            WalletLifecycleError,
            WssRpcError,
            WalletPoolError,
            ValueError,
        ) as exc:
            self._master_ready = False
            self._master_error = str(exc)
            if required:
                raise MasterSwitchError(str(exc)) from exc
            return False
        self._master_ready = True
        self._master_error = ""
        return True

    def set_master_enabled(self, enabled: bool) -> bool:
        with self._control_lock:
            if enabled:
                try:
                    self._refresh_master_readiness(required=True)
                except MasterSwitchError as exc:
                    with self._broadcast_gate:
                        self._automation_enabled = False
                    self._automation_error = str(exc)
                    self.store.set_runtime("automation_enabled", False)
                    raise
            with self._broadcast_gate:
                self._automation_enabled = bool(enabled)
            self._automation_error = ""
            self.store.set_runtime("automation_enabled", self._automation_enabled)
        if enabled:
            self._start_x_stream()
            self._start_portal_copy()
            self._trigger.set()
        else:
            self._stop_x_stream()
            self._stop_portal_copy()
        return self._automation_enabled

    def set_automation_enabled(self, enabled: bool) -> bool:
        return self.set_master_enabled(enabled)

    def refresh_wallet_balances(self) -> bool:
        return self.wallet_lifecycle.trigger_refresh()

    def sweep_wallet_group(self, group_id: str) -> dict[str, Any]:
        try:
            self.set_master_enabled(False)
            result = self.wallet_lifecycle.request_sweep(group_id)
            result["master_enabled"] = False
            return result
        except WalletLifecycleError:
            raise

    def state(self) -> dict[str, Any]:
        x_stream = self.x_stream.state()
        x_stream["enabled"] = self._automation_enabled
        x_stream["thread_alive"] = bool(
            self._x_thread and self._x_thread.is_alive()
        )
        publisher = self.publisher.state()
        portal_copy = self.portal_copy.state(
            enabled=(
                self._automation_enabled and self.settings.portal_copy_enabled
            ),
            thread_alive=bool(
                self._portal_copy_thread
                and self._portal_copy_thread.is_alive()
            ),
        )
        portal_copy["queued_jobs"] = self._portal_copy_queued
        portal_copy["error"] = self._portal_copy_error or portal_copy["last_error"]
        master = {
            "enabled": self._automation_enabled,
            "ready": self._master_ready,
            "broadcast_in_flight": self._broadcast_in_flight,
            "error": self._automation_error or self._master_error,
        }
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "collecting": self._run_lock.locked(),
            "last_run": self._last_run or self.store.runtime().get("last_run", {}),
            "tikhub_configured": bool(self.settings.tikhub_api_key),
            "x_stream": x_stream,
            "publisher": publisher,
            "portal_copy": portal_copy,
            "master": master,
            "automation": {
                "enabled": self._automation_enabled,
                "error": self._automation_error,
                "queued_jobs": self._automation_queued,
                "publisher_error": self._publisher_error,
            },
            "wallet_pool": self.wallet_pool.state(),
            "wallet_groups": self.wallet_lifecycle.state(),
        }
