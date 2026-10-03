from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Any, Iterable

from .config import HotspotSettings
from .detector import HotspotDetector
from .models import SocialPost, Trend
from .publisher import PortalPublisher, PublisherError, publisher_from_settings
from .storage import HotspotStore
from .wallets import WalletPool, WalletPoolError
from .wss_rpc import WssRpcError
from .xstream import XFilteredStream, source_channel_for


class MasterSwitchError(RuntimeError):
    pass


class HotspotService:
    def __init__(
        self,
        settings: HotspotSettings,
    ) -> None:
        self.settings = settings
        self.store = HotspotStore(settings.database_path)
        self.x_stream = XFilteredStream(
            settings.x_bearer_token,
            settings.x_api_base,
            settings.x_stream_rule_specs(),
            settings.request_timeout_seconds,
            settings.account_channels(),
        )
        self.wallet_pool = WalletPool(settings.wallet_registry_path)
        self.publisher = publisher_from_settings(settings)
        self.detector = HotspotDetector(
            settings.rules,
            settings.priority_accounts,
            (*settings.monitored_accounts, *settings.discovery_accounts),
        )
        runtime = self.store.runtime()
        self._automation_enabled = bool(runtime.get("automation_enabled", False))
        self._automation_error = ""
        self._master_ready = False
        self._master_error = ""
        self._publisher_error = ""
        self._automation_queued = 0
        self._source_lag_p50: int | None = None
        self._source_lag_p95: int | None = None
        self._last_run: dict[str, Any] = {}
        self._stop = threading.Event()
        self._x_stop = threading.Event()
        self._trigger = threading.Event()
        self._thread: threading.Thread | None = None
        self._x_thread: threading.Thread | None = None
        self._publisher_thread: threading.Thread | None = None
        self._control_lock = threading.RLock()
        self._broadcast_gate = threading.Lock()
        self._broadcast_in_flight = False
        self._run_lock = threading.Lock()
        self._ingest_lock = threading.Lock()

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
            return {"auto_jobs": 0, "auto_candidates": 0}
        jobs = 0
        queued_candidates = 0
        mode = str(self.publisher.state().get("mode", "dry_run"))
        self._automation_error = ""
        for candidate in candidates:
            if candidate.state != "ready" or candidate.auto_action != "launch":
                continue
            stored = self.store.candidate(candidate.candidate_id)
            if not stored or stored.get("state") != "ready":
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
                break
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
                self._automation_error = str(exc)
                continue
            jobs += len(proposals)
            queued_candidates += 1
        self._automation_queued += jobs
        return {"auto_jobs": jobs, "auto_candidates": queued_candidates}

    def _on_stream_post(self, post: SocialPost) -> None:
        if not self._automation_enabled:
            return
        now = int(time.time())
        self._ingest((post,), (), now)
        self._trigger.set()

    def run_once(self) -> dict[str, Any]:
        if not self._run_lock.acquire(blocking=False):
            return {"ok": False, "error": "collection already running"}
        started = time.monotonic()
        now = int(time.time())
        try:
            counts = self._ingest((), (), now)
            result = {
                "ok": True,
                **counts,
                "errors": [],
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
                "errors": [],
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
                self.store.complete_launch_job(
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
                    self.store.complete_launch_job(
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

    def _end_broadcast(self) -> None:
        with self._broadcast_gate:
            self._broadcast_in_flight = False

    def _publish_loop(self) -> None:
        self.store.recover_stale_launch_jobs(int(time.time()) - 300)
        while not self._stop.is_set():
            if not self._automation_enabled or not isinstance(
                self.publisher, PortalPublisher
            ):
                self._stop.wait(0.5)
                continue
            now = int(time.time())
            if self._reconcile_broadcast(now):
                self._stop.wait(0.5)
                continue
            job = self.store.claim_due_launch_job(now)
            if job is None:
                self._stop.wait(0.5)
                continue
            broadcasting = False
            try:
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
                    self.store.complete_launch_job(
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
            except (PublisherError, WssRpcError, KeyError, ValueError) as exc:
                self._publisher_error = str(exc)
                if not broadcasting:
                    self.store.retry_or_fail_launch_job(
                        job,
                        now=int(time.time()),
                        error=str(exc),
                    )
            except Exception as exc:
                self._publisher_error = f"unexpected publisher error: {exc}"
                if not broadcasting:
                    self.store.retry_or_fail_launch_job(
                        job,
                        now=int(time.time()),
                        error=self._publisher_error,
                    )

    def _run_publisher(self) -> None:
        try:
            self._publish_loop()
        finally:
            self.store.close()

    def start_background(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._refresh_master_readiness()
        if self._automation_enabled and not self._master_ready:
            self._automation_enabled = False
            self.store.set_runtime("automation_enabled", False)
        self._stop.clear()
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

    def stop(self) -> None:
        self._stop.set()
        self._trigger.set()
        self._stop_x_stream()
        if self._thread:
            self._thread.join(timeout=self.settings.request_timeout_seconds * 4 + 5)
        if self._publisher_thread:
            self._publisher_thread.join(
                timeout=self.settings.request_timeout_seconds * 4 + 5
            )
        self.publisher.close()
        self.store.close()

    def _refresh_master_readiness(self, *, required: bool = False) -> bool:
        try:
            if not self.x_stream.configured:
                raise MasterSwitchError("X 实时流尚未配置")
            enabled_wallets = sum(
                bool(item.get("enabled", True)) for item in self.wallet_pool.wallets()
            )
            if enabled_wallets < self.settings.rules.variants_per_post:
                raise MasterSwitchError("启用的钱包数量少于每帖版本数")
            if self.settings.publish_mode == "portal":
                if not isinstance(self.publisher, PortalPublisher):
                    detail = str(
                        self.publisher.state().get("detail", "链上发布器尚未配置")
                    )
                    raise MasterSwitchError(detail)
                self.publisher.preflight()
        except (
            MasterSwitchError,
            PublisherError,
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
            self._trigger.set()
        else:
            self._stop_x_stream()
        return self._automation_enabled

    def set_automation_enabled(self, enabled: bool) -> bool:
        return self.set_master_enabled(enabled)

    def state(self) -> dict[str, Any]:
        x_stream = self.x_stream.state()
        x_stream["enabled"] = self._automation_enabled
        x_stream["thread_alive"] = bool(self._x_thread and self._x_thread.is_alive())
        publisher = self.publisher.state()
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
            "x_stream": x_stream,
            "publisher": publisher,
            "master": master,
            "automation": {
                "enabled": self._automation_enabled,
                "error": self._automation_error,
                "queued_jobs": self._automation_queued,
                "publisher_error": self._publisher_error,
            },
            "wallet_pool": self.wallet_pool.state(),
        }
