from __future__ import annotations

import hashlib
import json
import queue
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
from .launch_radar import LaunchRadarDetector, launch_notification_reasons
from .material import MaterialProcessor
from .models import SocialPost, Trend
from .nft_mint import (
    NFT_MINT_PORTFOLIO_CONFIRMATION,
    NFT_MINT_PORTFOLIO_PROFILE_IDS,
    NFT_MINT_PROFILES,
    NftMintEngine,
    NftMintError,
)
from .noxa_launch import normalize_launch_platform
from .portal_copy import BlockscoutError, PortalCopyMonitor, candidate_from_creation
from .pons_copy import PonsCopyError, PonsCopyMonitor, candidate_from_signal
from .publisher import (
    InsufficientWalletFunds,
    PortalPublisher,
    PublisherError,
    publisher_from_settings,
)
from .pushplus import PushPlusClient, launch_project_message
from .sniper import SniperEngine, SniperError
from .storage import HotspotStore
from .tikhub import TikHubClient, TikHubError, load_fixture
from .token_identity import OnchainTokenIdentityResolver
from .twitterapi_io import TwitterApiIoStream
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
        self.twitterapi_io_stream = TwitterApiIoStream(
            settings.twitterapi_io_api_key,
            settings.twitterapi_io_api_base,
            settings.twitterapi_io_wss_url,
            settings.twitterapi_io_rule_specs(),
            settings.request_timeout_seconds,
            settings.twitterapi_io_rule_interval_seconds,
            settings.twitterapi_io_backfill_seconds,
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
                token_identity_resolver=OnchainTokenIdentityResolver(
                    blockscout_url=settings.portal_copy_blockscout_url,
                    rpc_url=(
                        settings.portal_copy_public_rpc_url
                        or settings.wallet_balance_public_rpc_url
                    ),
                    timeout=min(3, settings.request_timeout_seconds),
                ),
            ),
            variant_policy=VariantPolicy(
                settings.heat,
                settings.always_three_accounts,
            ),
        )
        self._launch_radar_important_accounts = (
            settings.launch_radar_important_accounts
        )
        self.launch_radar = LaunchRadarDetector(
            settings.launch_radar_official_accounts,
            settings.launch_radar_third_party_accounts,
            self._launch_radar_important_accounts,
            settings.bankr_bot_accounts,
        )
        self.launch_radar_pushplus = PushPlusClient(
            settings.launch_radar_pushplus_token,
            timeout_seconds=min(6, settings.request_timeout_seconds),
        )
        self.heat_policy = HeatPolicy(settings.heat)
        self.fixture_path = Path(fixture_path) if fixture_path else None
        self.fixture_rebase = fixture_rebase
        self._trends: list[Trend] = []
        self._last_trend_fetch = 0
        self._last_account_fetch = 0
        self._last_discovery_fetch = 0
        self._last_launch_radar_fetch = 0
        runtime = self.store.runtime()
        try:
            self._launch_platform = normalize_launch_platform(
                runtime.get("launch_platform", "flap")
            )
        except ValueError:
            self._launch_platform = "flap"
        if isinstance(self.publisher, PortalPublisher):
            self.publisher.set_launch_platform(self._launch_platform)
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
        self.pons_copy = PonsCopyMonitor(
            wss_url=settings.robinhood_wss_url,
            api_base=settings.pons_api_base,
            factory_address=settings.pons_factory_address,
            chain_id=settings.robinhood_chain_id,
            trusted_deployers=settings.pons_trusted_deployers,
            initial_buy_threshold_wei=settings.pons_initial_buy_threshold_wei,
            max_age_seconds=settings.pons_copy_max_age_seconds,
            timeout=settings.request_timeout_seconds,
        )
        self._automation_enabled = bool(runtime.get("automation_enabled", False))
        self._automation_error = ""
        self._master_ready = False
        self._master_error = ""
        self._publisher_error = ""
        self._portal_copy_error = ""
        self._portal_copy_queued = 0
        self._pons_copy_error = ""
        self._pons_copy_queued = 0
        self._automation_queued = 0
        self._last_wallet_funding_refresh = 0
        self._last_stale_queue_cleanup = 0
        self._source_lag_p50: int | None = None
        self._source_lag_p95: int | None = None
        self._last_run: dict[str, Any] = {}
        self._last_launch_radar_run: dict[str, Any] = {}
        self._launch_radar_error = ""
        self._launch_radar_detected = 0
        self._launch_radar_push_last_error = ""
        self._launch_radar_push_queue: queue.Queue[str] = queue.Queue(
            maxsize=128
        )
        self._launch_radar_push_pending: set[str] = set()
        self._launch_radar_push_retry_at: dict[str, int] = {}
        self._stop = threading.Event()
        self._x_stop = threading.Event()
        self._twitterapi_io_stop = threading.Event()
        self._portal_copy_stop = threading.Event()
        self._pons_copy_stop = threading.Event()
        self._trigger = threading.Event()
        self._thread: threading.Thread | None = None
        self._x_thread: threading.Thread | None = None
        self._twitterapi_io_thread: threading.Thread | None = None
        self._portal_copy_thread: threading.Thread | None = None
        self._pons_copy_thread: threading.Thread | None = None
        self._launch_radar_push_thread: threading.Thread | None = None
        self._publisher_threads: list[threading.Thread] = []
        self._control_lock = threading.RLock()
        self._broadcast_gate = threading.Lock()
        self._broadcast_in_flight_count = 0
        self._wallet_publish_locks_guard = threading.Lock()
        self._wallet_publish_locks: dict[str, threading.Lock] = {}
        self._run_lock = threading.Lock()
        self._ingest_lock = threading.Lock()
        self._launch_radar_lock = threading.RLock()
        self._launch_radar_push_lock = threading.Lock()
        self.wallet_lifecycle = WalletLifecycleManager(
            settings,
            self.wallet_pool,
            self.store,
            master_enabled=lambda: self._automation_enabled
            and not bool(getattr(self, "sniper", None) and self.sniper.armed)
            and not self._nft_mint_any_busy(),
            wake_publisher=self._resume_ready_candidates,
            operation_gate=self._ingest_lock,
            exclusive_wallet_busy=lambda: bool(
                getattr(self, "sniper", None) and self.sniper.armed
            )
            or self._nft_mint_any_busy(),
            launch_platform=lambda: self._launch_platform,
        )
        self.sniper = SniperEngine(
            settings,
            self.store,
            self.wallet_pool,
            self._wallet_publish_lock,
        )
        self.nft_mint = NftMintEngine(
            settings,
            self.store,
            self.wallet_pool,
            self._wallet_publish_lock,
        )
        self.nft_mints: dict[str, NftMintEngine] = {
            self.nft_mint.profile.profile_id: self.nft_mint,
        }
        for profile_id in NFT_MINT_PORTFOLIO_PROFILE_IDS:
            self.nft_mints[profile_id] = NftMintEngine(
                settings,
                self.store,
                self.wallet_pool,
                self._wallet_publish_lock,
                profile=NFT_MINT_PROFILES[profile_id],
                rpc_factory=self.nft_mint._ensure_rpc,
                owns_rpc=False,
            )
        self._nft_portfolio_plans: dict[str, dict[str, Any]] = {}
        self._active_nft_portfolio_digest = ""

    def _nft_mint_engines(self) -> list[NftMintEngine]:
        engines = getattr(self, "nft_mints", None)
        if isinstance(engines, dict) and engines:
            return list(engines.values())
        legacy = getattr(self, "nft_mint", None)
        return [legacy] if legacy is not None else []

    def _nft_mint_any_armed(self) -> bool:
        return any(bool(engine.armed) for engine in self._nft_mint_engines())

    def _nft_mint_any_busy(self) -> bool:
        if self._nft_mint_any_armed():
            return True
        store = getattr(self, "store", None)
        getter = getattr(store, "inflight_nft_mint_orders", None)
        if not callable(getter):
            return False
        try:
            return bool(getter(limit=1))
        except (RuntimeError, TypeError):
            return False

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
        if (
            self.x_stream.connected
            or self.twitterapi_io_stream.connected
        ):
            return [], []
        if not self.settings.tikhub_api_key:
            if (
                self.fixture_path is not None
                or self.x_stream.configured
                or self.twitterapi_io_stream.configured
            ):
                return [], []
            return [], [
                "no live source configured: set X_BEARER_TOKEN, "
                "TWITTERAPI_IO_KEY, or TIKHUB_API_KEY"
            ]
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

    def _launch_radar_enabled(self) -> bool:
        return bool(
            getattr(
                getattr(self, "settings", None),
                "launch_radar_enabled",
                False,
            )
        )

    def _social_sources_required(self) -> bool:
        return bool(
            getattr(self, "_automation_enabled", False)
            or getattr(getattr(self, "sniper", None), "armed", False)
            or self._launch_radar_enabled()
        )

    def _ingest_launch_radar(
        self,
        posts: Iterable[SocialPost],
        *,
        now: int,
        provider: str,
    ) -> dict[str, int]:
        if not self._launch_radar_enabled():
            return {"launch_radar_detected": 0, "launch_radar_upserted": 0}
        post_rows = tuple(posts)
        if not post_rows:
            return {"launch_radar_detected": 0, "launch_radar_upserted": 0}
        with self._launch_radar_lock:
            projects = self.launch_radar.detect(
                post_rows,
                now=now,
                provider=provider,
            )
            upserted = self.store.upsert_launch_projects(projects)
            self._launch_radar_detected += len(projects)
        if projects:
            self._queue_launch_radar_notifications(now=now)
        return {
            "launch_radar_detected": len(projects),
            "launch_radar_upserted": upserted,
        }

    def _launch_push_eligible(self, project: dict[str, Any]) -> bool:
        return bool(
            str(project.get("status", "")).lower()
            in {"new", "prepared"}
            and str(project.get("source_kind", "")).lower()
            in {"official", "important"}
            and launch_notification_reasons(project)
            and int(project.get("notified_at", 0) or 0) == 0
        )

    def _launch_push_error(self, error: BaseException) -> str:
        value = str(error).replace("\r", " ").replace("\n", " ").strip()
        token = self.launch_radar_pushplus.token
        if token:
            value = value.replace(token, "[redacted]")
        return value[:240] or error.__class__.__name__

    def _queue_launch_radar_notifications(
        self,
        *,
        now: int | None = None,
    ) -> int:
        if (
            not self._launch_radar_enabled()
            or not self.launch_radar_pushplus.configured
        ):
            return 0
        timestamp = int(now or time.time())
        try:
            projects = self.store.pending_launch_project_notifications(
                limit=100,
            )
        except Exception as exc:
            # Push delivery is an optional side channel. A transient SQLite
            # failure must never abort an X stream callback, prevent the
            # website from starting, or terminate the notification worker.
            self._launch_radar_push_last_error = self._launch_push_error(exc)
            return 0
        queued = 0
        for project in projects:
            project_id = str(project.get("project_id", "")).strip()
            if (
                not project_id
                or not self._launch_push_eligible(project)
                or self._launch_radar_push_retry_at.get(project_id, 0)
                > timestamp
            ):
                continue
            with self._launch_radar_push_lock:
                if project_id in self._launch_radar_push_pending:
                    continue
                self._launch_radar_push_pending.add(project_id)
                try:
                    self._launch_radar_push_queue.put_nowait(project_id)
                except queue.Full:
                    self._launch_radar_push_pending.discard(project_id)
                    self._launch_radar_push_last_error = (
                        "PushPlus notification queue is full"
                    )
                    break
            queued += 1
        return queued

    def _run_launch_radar_pushplus(self) -> None:
        next_scan = 0.0
        try:
            while not self._stop.is_set():
                try:
                    project_id = self._launch_radar_push_queue.get(
                        timeout=0.5
                    )
                except queue.Empty:
                    if time.monotonic() >= next_scan:
                        self._queue_launch_radar_notifications()
                        next_scan = time.monotonic() + 5.0
                    continue
                try:
                    project = self.store.launch_project(project_id)
                    if not project or not self._launch_push_eligible(project):
                        continue
                    title, content = launch_project_message(project)
                    self.launch_radar_pushplus.send(title, content)
                    self.store.mark_launch_project_notified(
                        project_id,
                        notified_at=int(time.time()),
                    )
                    self._launch_radar_push_retry_at.pop(project_id, None)
                    self._launch_radar_push_last_error = ""
                except Exception as exc:
                    self._launch_radar_push_last_error = (
                        self._launch_push_error(exc)
                    )
                    self._launch_radar_push_retry_at[project_id] = (
                        int(time.time()) + 60
                    )
                finally:
                    with self._launch_radar_push_lock:
                        self._launch_radar_push_pending.discard(project_id)
                    self._launch_radar_push_queue.task_done()
        finally:
            self.store.close()

    def _start_launch_radar_pushplus(self) -> None:
        if (
            not self._launch_radar_enabled()
            or not self.launch_radar_pushplus.configured
            or (
                self._launch_radar_push_thread
                and self._launch_radar_push_thread.is_alive()
            )
        ):
            return
        self._launch_radar_push_thread = threading.Thread(
            target=self._run_launch_radar_pushplus,
            name="hotspot-launch-radar-pushplus",
            daemon=True,
        )
        self._launch_radar_push_thread.start()
        self._queue_launch_radar_notifications()

    def _live_launch_radar_posts(
        self,
        now: int,
    ) -> tuple[list[SocialPost], list[str]]:
        if not self._launch_radar_enabled():
            return [], []
        if self.x_stream.connected or self.twitterapi_io_stream.connected:
            return [], []
        if not self.settings.tikhub_api_key:
            return [], []
        if (
            now - self._last_launch_radar_fetch
            < self.settings.launch_radar_poll_seconds
        ):
            return [], []
        self._last_launch_radar_fetch = now
        queries = self.settings.launch_radar_tikhub_search_queries()
        if not queries:
            return [], []
        posts: dict[str, SocialPost] = {}
        errors: list[str] = []
        with ThreadPoolExecutor(max_workers=min(4, len(queries))) as executor:
            futures = {
                executor.submit(self.tikhub.search, query): query
                for query in queries
            }
            for future in as_completed(futures):
                query = futures[future]
                try:
                    for post in future.result():
                        posts[post.post_id] = post
                except (TikHubError, SourceError) as exc:
                    errors.append(f"launch radar {query[:60]}: {exc}")
        return list(posts.values()), errors

    def run_launch_radar_once(self) -> dict[str, Any]:
        if not self._launch_radar_enabled():
            return {
                "ok": False,
                "enabled": False,
                "detected": 0,
                "upserted": 0,
            }
        if not self._launch_radar_lock.acquire(blocking=False):
            return {
                "ok": False,
                "enabled": True,
                "error": "launch radar collection already running",
            }
        started = time.monotonic()
        now = int(time.time())
        errors: list[str] = []
        try:
            posts, source_errors = self._live_launch_radar_posts(now)
            errors.extend(source_errors)
            counts = self._ingest_launch_radar(
                posts,
                now=now,
                provider="tikhub",
            )
            self.store.prune_launch_projects(
                now - self.settings.launch_radar_retention_hours * 3_600
            )
            result = {
                "ok": True,
                "enabled": True,
                "fetched_posts": len(posts),
                "detected": counts["launch_radar_detected"],
                "upserted": counts["launch_radar_upserted"],
                "errors": errors,
                "duration_ms": round(
                    (time.monotonic() - started) * 1_000
                ),
                "finished_at": int(time.time()),
            }
            self._last_launch_radar_run = result
            self._launch_radar_error = "; ".join(errors)
            self.store.set_runtime("launch_radar_last_run", result)
            return result
        except Exception as exc:
            result = {
                "ok": False,
                "enabled": True,
                "error": str(exc),
                "errors": errors,
                "duration_ms": round(
                    (time.monotonic() - started) * 1_000
                ),
                "finished_at": int(time.time()),
            }
            self._last_launch_radar_run = result
            self._launch_radar_error = str(exc)
            self.store.set_runtime("launch_radar_last_run", result)
            return result
        finally:
            self._launch_radar_lock.release()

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
            is_source_copy = (
                str(stored.get("category", "")).lower()
                in {"portal_copy", "pons_copy"}
                and bool(stored.get("source_token_address"))
            )
            if not is_source_copy:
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
                assignments = self.wallet_pool.select_many(
                    requested,
                    now,
                    exclude_slots=(
                        (self.settings.sniper_wallet_slot,)
                        if self.sniper.armed
                        else ()
                    ),
                )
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
                    launch_platform=self._launch_platform,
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

    def _on_stream_post(
        self,
        post: SocialPost,
        *,
        provider: str = "x",
    ) -> None:
        if self._launch_radar_enabled():
            try:
                self._ingest_launch_radar(
                    (post,),
                    now=int(time.time()),
                    provider=provider,
                )
                self._launch_radar_error = ""
            except Exception as exc:
                # Radar failures are isolated from the latency-sensitive sniper
                # callback and from the existing launch automation detector.
                self._launch_radar_error = str(exc)
        self.sniper.on_post(post)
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
            launch_radar_counts = self._ingest_launch_radar(
                (*live_posts, *fixture_posts),
                now=now,
                provider=(
                    "tikhub" if live_posts else "fixture"
                ),
            )
            result = {
                "ok": True,
                **counts,
                **launch_radar_counts,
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
                    if self._social_sources_required():
                        self._start_x_stream()
                        self._start_twitterapi_io_stream()
                    else:
                        self._start_twitterapi_io_cleanup()
                    if self._launch_radar_enabled():
                        self.run_launch_radar_once()
                    wait_seconds = (
                        min(
                            5.0,
                            max(
                                0.5,
                                float(
                                    self.settings.launch_radar_poll_seconds
                                ),
                            ),
                        )
                        if self._launch_radar_enabled()
                        else 0.5
                    )
                    self._trigger.wait(wait_seconds)
                    self._trigger.clear()
                    continue
                self._start_x_stream()
                self._start_twitterapi_io_stream()
                self.run_launch_radar_once()
                self.run_once()
                self._trigger.wait(self.settings.interval_seconds)
                self._trigger.clear()
        finally:
            self.store.close()

    def _run_x_stream(self) -> None:
        try:
            self.x_stream.run(
                lambda post: self._on_stream_post(
                    post,
                    provider="x_official",
                ),
                self._x_stop,
            )
        finally:
            self.store.close()

    def _start_x_stream(self) -> None:
        with self._control_lock:
            if (
                not self._social_sources_required()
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

    def _stop_x_stream(self, *, force: bool = False) -> None:
        with self._control_lock:
            if not force and self._social_sources_required():
                return
            thread = self._x_thread
            self._x_stop.set()
            self.x_stream.close()
        if thread and thread is not threading.current_thread():
            thread.join(timeout=5)
        with self._control_lock:
            if self._x_thread is thread and (
                thread is None or not thread.is_alive()
            ):
                self._x_thread = None

    def _run_twitterapi_io_stream(self) -> None:
        try:
            self.twitterapi_io_stream.run(
                lambda post: self._on_stream_post(
                    post,
                    provider="twitterapi_io",
                ),
                self._twitterapi_io_stop,
            )
        finally:
            self.store.close()

    def _run_twitterapi_io_cleanup(self) -> None:
        try:
            self.twitterapi_io_stream.deactivate_rules()
        except SourceError:
            pass
        finally:
            self.store.close()

    def _start_twitterapi_io_stream(self) -> None:
        with self._control_lock:
            if (
                not self._social_sources_required()
                or self._stop.is_set()
                or not self.twitterapi_io_stream.configured
                or (
                    self._twitterapi_io_thread
                    and self._twitterapi_io_thread.is_alive()
                )
            ):
                return
            self._twitterapi_io_stop.clear()
            self._twitterapi_io_thread = threading.Thread(
                target=self._run_twitterapi_io_stream,
                name="hotspot-twitterapi-io-stream",
                daemon=True,
            )
            self._twitterapi_io_thread.start()

    def _stop_twitterapi_io_stream(self, *, force: bool = False) -> None:
        with self._control_lock:
            if not force and self._social_sources_required():
                return
            thread = self._twitterapi_io_thread
            self._twitterapi_io_stop.set()
            self.twitterapi_io_stream.close()
        if thread and thread is not threading.current_thread():
            thread.join(timeout=5)
        with self._control_lock:
            if self._twitterapi_io_thread is thread and (
                thread is None or not thread.is_alive()
            ):
                self._twitterapi_io_thread = None

    def _start_twitterapi_io_cleanup(self) -> None:
        with self._control_lock:
            if (
                self._social_sources_required()
                or self._stop.is_set()
                or not self.twitterapi_io_stream.needs_deactivation
                or (
                    self._twitterapi_io_thread
                    and self._twitterapi_io_thread.is_alive()
                )
            ):
                return
            self._twitterapi_io_thread = threading.Thread(
                target=self._run_twitterapi_io_cleanup,
                name="hotspot-twitterapi-io-cleanup",
                daemon=True,
            )
            self._twitterapi_io_thread.start()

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

    def _run_pons_copy(self) -> None:
        try:
            while not self._stop.is_set() and not self._pons_copy_stop.is_set():
                if not self._automation_enabled:
                    self._pons_copy_stop.wait(0.5)
                    continue
                failed = False
                try:
                    now = int(time.time())
                    signals = self.pons_copy.poll(now=now)
                    if signals:
                        candidates = [candidate_from_signal(item) for item in signals]
                        with self._ingest_lock:
                            self.store.upsert_candidates(candidates)
                            queued = self._auto_queue(candidates, now)
                        self._pons_copy_queued += int(queued["auto_jobs"])
                    self._pons_copy_error = ""
                except (PonsCopyError, WssRpcError, ValueError, TypeError) as exc:
                    failed = True
                    self._pons_copy_error = str(exc)
                    self.pons_copy.last_error = str(exc)
                    self.pons_copy.disconnect()
                wait_seconds = (
                    1.0
                    if self.pons_copy.uses_wss and failed
                    else (
                        0.0
                        if self.pons_copy.uses_wss
                        else max(
                            0.2,
                            float(self.settings.pons_copy_poll_seconds),
                        )
                    )
                )
                if wait_seconds:
                    self._pons_copy_stop.wait(wait_seconds)
        finally:
            self.pons_copy.disconnect()
            self.store.close()

    def _start_pons_copy(self) -> None:
        with self._control_lock:
            if (
                not self.settings.pons_copy_enabled
                or not self._automation_enabled
                or self._stop.is_set()
                or (
                    self._pons_copy_thread
                    and self._pons_copy_thread.is_alive()
                )
            ):
                return
            self._pons_copy_stop.clear()
            self._pons_copy_thread = threading.Thread(
                target=self._run_pons_copy,
                name="hotspot-pons-copy",
                daemon=True,
            )
            self._pons_copy_thread.start()

    def _stop_pons_copy(self) -> None:
        with self._control_lock:
            thread = self._pons_copy_thread
            self._pons_copy_stop.set()
        self.pons_copy.disconnect()
        if thread and thread is not threading.current_thread():
            thread.join(timeout=self.settings.request_timeout_seconds + 5)
        with self._control_lock:
            if self._pons_copy_thread is thread:
                self._pons_copy_thread = None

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
                    error=(
                        f"{str(job.get('launch_platform', 'flap')).upper()} "
                        "launch transaction reverted"
                    ),
                    max_attempts=int(job.get("attempt_count", 1)),
                )
            elif state == "missing" and now - int(job.get("updated_at", 0)) >= 15:
                if not self._begin_broadcast():
                    return True
                try:
                    proposal = self.publisher.build_transaction(job)
                    self.store.update_launch_job(
                        int(job["job_id"]),
                        status="broadcasting",
                        proposal=proposal,
                        now=int(time.time()),
                        error="rebuilt after transaction was absent from the mempool",
                    )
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
        except (PublisherError, WssRpcError, KeyError, ValueError) as exc:
            self._publisher_error = str(exc)
        return True

    def _begin_broadcast(self) -> bool:
        with self._broadcast_gate:
            if not self._automation_enabled:
                return False
            self._broadcast_in_flight_count += 1
            return True

    def _wallet_publish_lock(self, wallet_address: str) -> threading.Lock:
        key = wallet_address.strip().lower()
        with self._wallet_publish_locks_guard:
            return self._wallet_publish_locks.setdefault(key, threading.Lock())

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
            with self._ingest_lock:
                replacement = self.wallet_pool.select_many(
                    1,
                    now,
                    exclude_slots=(
                        (self.settings.sniper_wallet_slot,)
                        if self.sniper.armed
                        else ()
                    ),
                    exclude_addresses=used_addresses,
                )[0]
                self.store.reassign_launch_job(
                    int(job["job_id"]),
                    wallet_slot=replacement.slot,
                    wallet_address=replacement.address,
                    now=now,
                    error=f"reassigned after {error.slot} became underfunded",
                )
        except WalletPoolError:
            self.store.defer_launch_job(
                job,
                now=now,
                delay_seconds=self.settings.funding_refresh_seconds,
                error=str(error),
            )
            return False
        return True

    def _end_broadcast(self) -> None:
        with self._broadcast_gate:
            self._broadcast_in_flight_count = max(
                0,
                self._broadcast_in_flight_count - 1,
            )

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
        media_fingerprint = str(job.get("media_fingerprint") or "")
        required_authors = 2 if stage == "early" else 3
        spread_authors = self.store.media_spread_authors(
            candidate_id=str(job["candidate_id"]),
            media_fingerprint=media_fingerprint,
            since=now - self.settings.heat.absolute_max_age_seconds,
        )
        if len(spread_authors) >= required_authors:
            job["heat_observation"] = initial.public_dict()
            job["heat_decision"] = {
                "passed": True,
                "stage": stage,
                "reason": "cross_author_media_spread",
                "distinct_authors": len(spread_authors),
                "required_authors": required_authors,
                "authors": list(spread_authors),
                "observation": initial.public_dict(),
            }
            self.store.update_launch_job(
                int(job["job_id"]),
                status="preparing",
                proposal=job,
                now=now,
            )
            return True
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

    def _process_launch_job(self, job: dict[str, Any]) -> None:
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
                return
            if not heat_passed:
                decision = job.get("heat_decision", {})
                self.store.cancel_launch_jobs_from(
                    str(job["candidate_id"]),
                    int(job["variant_index"]),
                    now=int(time.time()),
                    reason=str(decision.get("reason", "heat gate rejected")),
                )
                return

        wallet_lock = self._wallet_publish_lock(str(job.get("wallet_address", "")))
        if not wallet_lock.acquire(blocking=False):
            self.store.defer_launch_job(
                job,
                now=int(time.time()),
                delay_seconds=1,
                error="wallet publisher is busy",
            )
            return
        broadcasting = False
        try:
            try:
                proposal = self.publisher.prepare(job)
                resolved_image_url = str(
                    proposal.get("resolved_image_url", "")
                ).strip()
                if (
                    resolved_image_url
                    and str(proposal.get("category", "")) == "pons_copy"
                ):
                    source_media_url = str(
                        proposal.get("source_media_url")
                        or proposal.get("selected_image_url")
                        or resolved_image_url
                    )
                    self.store.update_candidate_media(
                        str(job["candidate_id"]),
                        source_media_url=source_media_url,
                        image_url=resolved_image_url,
                        media_status=(
                            "direct"
                            if source_media_url == resolved_image_url
                            else "resolved"
                        ),
                    )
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
                    return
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
        finally:
            wallet_lock.release()

    def _publish_loop(self, worker_index: int) -> None:
        if worker_index == 0:
            self.store.recover_stale_launch_jobs(int(time.time()) - 300)
        while not self._stop.is_set():
            if not self._automation_enabled or not isinstance(
                self.publisher, PortalPublisher
            ):
                self._stop.wait(0.5)
                continue
            now = int(time.time())
            if worker_index == 0:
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
                if (
                    self._broadcast_in_flight_count == 0
                    and self._reconcile_broadcast(now)
                ):
                    self._stop.wait(0.5)
                    continue
            job = self.store.claim_due_launch_job(now)
            if job is None:
                self._stop.wait(0.25)
                continue
            self._process_launch_job(job)

    def _run_publisher(self, worker_index: int) -> None:
        try:
            self._publish_loop(worker_index)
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
        self._start_launch_radar_pushplus()
        self.wallet_lifecycle.start()
        if isinstance(self.publisher, PortalPublisher):
            worker_count = max(
                1,
                min(
                    int(self.settings.publisher_workers),
                    int(self.settings.wallet_group_size),
                ),
            )
            self._publisher_threads = [
                threading.Thread(
                    target=self._run_publisher,
                    args=(index,),
                    name=f"hotspot-portal-publisher-{index + 1}",
                    daemon=True,
                )
                for index in range(worker_count)
            ]
            for thread in self._publisher_threads:
                thread.start()
        self._thread = threading.Thread(
            target=self._loop,
            name="hotspot-radar",
            daemon=True,
        )
        self._thread.start()
        self._start_x_stream()
        self._start_twitterapi_io_stream()
        self._start_twitterapi_io_cleanup()
        self._start_portal_copy()
        self._start_pons_copy()

    def stop(self) -> None:
        self._stop.set()
        self._trigger.set()
        # Prevent the lifecycle monitor from starting a new rotation while the
        # sniper clears ``armed`` and waits out its final wallet broadcast.
        with self._broadcast_gate:
            self._automation_enabled = False
        with self._ingest_lock:
            for engine in reversed(self._nft_mint_engines()):
                engine.close()
            self.sniper.close()
        self._stop_x_stream(force=True)
        self._stop_twitterapi_io_stream(force=True)
        self._stop_portal_copy()
        self._stop_pons_copy()
        if self._launch_radar_push_thread:
            self._launch_radar_push_thread.join(timeout=7)
            if not self._launch_radar_push_thread.is_alive():
                self._launch_radar_push_thread = None
        if self._thread:
            self._thread.join(timeout=self.settings.request_timeout_seconds * 4 + 5)
        for thread in self._publisher_threads:
            thread.join(
                timeout=self.settings.request_timeout_seconds * 4 + 5
            )
        self._publisher_threads = []
        self.wallet_lifecycle.close()
        self.publisher.close()
        self.portal_copy.close()
        self.pons_copy.close()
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
                now = int(time.time())
                cancelled = self.store.cancel_stale_launch_jobs(
                    before=now - self.settings.queue_max_age_seconds,
                    now=now,
                    reason="launch queue expired while automation was stopped",
                )
                if cancelled:
                    self._sync_wallet_activity()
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
                if self._nft_mint_any_busy():
                    raise MasterSwitchError(
                        "NFT Mint is armed; disarm it before starting automation"
                    )
                try:
                    self._refresh_master_readiness(
                        required=True,
                        prepare_wallets=not bool(
                            getattr(self, "sniper", None) and self.sniper.armed
                        ),
                    )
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
            self._start_twitterapi_io_stream()
            self._start_portal_copy()
            self._start_pons_copy()
            self._trigger.set()
        else:
            self._stop_x_stream()
            self._stop_twitterapi_io_stream()
            self._start_twitterapi_io_cleanup()
            self._stop_portal_copy()
            self._stop_pons_copy()
        return self._automation_enabled

    def set_automation_enabled(self, enabled: bool) -> bool:
        return self.set_master_enabled(enabled)

    def set_launch_platform(self, platform: str) -> str:
        selected = normalize_launch_platform(platform)
        if not isinstance(self.publisher, PortalPublisher):
            raise MasterSwitchError(
                str(self.publisher.state().get("detail", "live publisher is unavailable"))
            )
        self.publisher.validate_platform(selected)
        self.publisher.refresh_wallet_funding(platform=selected)
        with self._control_lock:
            self._launch_platform = selected
            self.publisher.set_launch_platform(selected)
            self.store.set_runtime("launch_platform", selected)
            self._last_wallet_funding_refresh = int(time.time())
        self.wallet_lifecycle.trigger_refresh()
        return selected

    def launch_radar_status(
        self,
        state: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        normalized = str(state or "").strip().lower() or None
        projects = self.store.launch_projects(
            normalized,
            limit,
            since=0,
        )
        x_state = self.x_stream.state()
        third_party_state = self.twitterapi_io_stream.state()
        enabled = self._launch_radar_enabled()
        configured = bool(
            self.settings.x_bearer_token
            or self.settings.twitterapi_io_api_key
            or self.settings.tikhub_api_key
        )
        runtime = self.store.runtime()
        last_run = (
            self._last_launch_radar_run
            or runtime.get("launch_radar_last_run", {})
        )
        lock_available = self._launch_radar_lock.acquire(blocking=False)
        if lock_available:
            self._launch_radar_lock.release()
        x_source = {
            "configured": bool(self.settings.x_bearer_token),
            "connected": bool(x_state.get("connected")),
            "last_error": str(x_state.get("last_error", "")),
        }
        third_party_source = {
            "configured": bool(self.settings.twitterapi_io_api_key),
            "connected": bool(third_party_state.get("connected")),
            "last_error": str(
                third_party_state.get("last_error", "")
            ),
        }
        last_success_at = max(
            int(
                last_run.get("finished_at", 0)
                if isinstance(last_run, dict)
                else 0
            ),
            max(
                (
                    int(project.get("last_seen_at", 0) or 0)
                    for project in projects
                ),
                default=0,
            ),
        )
        tikhub_source = {
            "configured": bool(self.settings.tikhub_api_key),
            "connected": False,
            "last_success_at": last_success_at,
            "last_error": "",
        }
        running = bool(
            enabled
            and (
                (self._x_thread and self._x_thread.is_alive())
                or (
                    self._twitterapi_io_thread
                    and self._twitterapi_io_thread.is_alive()
                )
                or (
                    self.settings.tikhub_api_key
                    and self._thread
                    and self._thread.is_alive()
                )
            )
        )
        raw_counts = self.store.launch_project_counts()
        counts = {
            **raw_counts,
            "review": int(raw_counts.get("new", 0)),
            "all": max(
                0,
                int(raw_counts.get("all", 0))
                - int(raw_counts.get("ignored", 0)),
            ),
            "total": int(raw_counts.get("all", 0)),
        }
        stale = bool(
            enabled
            and last_success_at
            and int(time.time()) - last_success_at
            > max(90, self.settings.launch_radar_poll_seconds * 4)
            and not x_source["connected"]
            and not third_party_source["connected"]
        )
        sources = {
            "official_x": x_source,
            "x_official": x_source,
            "third_party": third_party_source,
            "twitterapi_io": third_party_source,
            "tikhub": tikhub_source,
        }
        pushplus_status = {
            "configured": bool(self.launch_radar_pushplus.configured),
            "mode": (
                "official_or_important_ca_or_official_future_launch"
            ),
            "last_error": self._launch_radar_push_last_error,
        }
        return {
            "enabled": enabled,
            "configured": configured,
            "running": running,
            "collecting": not lock_available,
            "error": self._launch_radar_error,
            "last_run": last_run,
            "last_success_at": last_success_at,
            "updated_at": last_success_at,
            "stale": stale,
            "status": {
                "enabled": enabled,
                "configured": configured,
                "running": running,
                "collecting": not lock_available,
                "last_success_at": last_success_at,
                "stale": stale,
                "error": self._launch_radar_error,
                "sources": sources,
                "pushplus": pushplus_status,
            },
            "total_detected": self._launch_radar_detected,
            "counts": counts,
            "sources": sources,
            "pushplus": pushplus_status,
            "official_accounts": list(
                self.settings.launch_radar_official_accounts
            ),
            "third_party_accounts": list(
                self.settings.launch_radar_third_party_accounts
            ),
            "important_accounts": list(
                self._launch_radar_important_accounts
            ),
            "projects": projects,
        }

    def prepare_launch_project(self, project_id: str) -> dict[str, Any]:
        # This is deliberately a watchlist transition only. It must never call
        # SniperEngine.start/preheat/submit, unlock a wallet, sign, or broadcast.
        project = self.store.set_launch_project_status(
            project_id,
            "prepared",
        )
        if project is None:
            raise KeyError("launch radar project not found")
        project["preparation_only"] = True
        project["trading_armed"] = False
        return project

    def ignore_launch_project(self, project_id: str) -> dict[str, Any]:
        project = self.store.set_launch_project_status(
            project_id,
            "ignored",
        )
        if project is None:
            raise KeyError("launch radar project not found")
        return project

    def sniper_status(self) -> dict[str, Any]:
        sniper = self.sniper.status()
        x_connected = bool(self.x_stream.connected)
        twitterapi_connected = bool(self.twitterapi_io_stream.connected)
        for account in sniper.get("accounts", []):
            if not isinstance(account, dict):
                continue
            if not bool(account.get("enabled", True)):
                account["configured"] = False
                account["connected"] = False
                account["source"] = "disabled"
                account["last_error"] = ""
                continue
            if x_connected:
                account["configured"] = bool(self.x_stream.configured)
                account["connected"] = True
                account["source"] = "x_stream"
                account["last_error"] = self.x_stream.last_error
            elif twitterapi_connected:
                account["configured"] = bool(self.twitterapi_io_stream.configured)
                account["connected"] = True
                account["source"] = "twitterapi_io"
                account["last_error"] = self.twitterapi_io_stream.last_error
            else:
                account["configured"] = bool(
                    self.x_stream.configured or self.twitterapi_io_stream.configured
                )
                account["connected"] = False
                account["last_error"] = (
                    self.x_stream.last_error
                    or self.twitterapi_io_stream.last_error
                )
        return {
            "sniper": sniper,
            "orders": self.store.sniper_orders(limit=100),
        }

    def start_sniper(self) -> dict[str, Any]:
        with self._ingest_lock:
            if self._nft_mint_any_busy():
                raise SniperError(
                    "NFT Mint is armed; disarm it before starting the token sniper"
                )
            operation = self.wallet_lifecycle.state().get("operation", {})
            if isinstance(operation, dict) and operation.get("status") == "running":
                raise SniperError("钱包组正在归集/轮换，完成前不能占用钱包 1")
            result = self.sniper.start()
            operation = self.wallet_lifecycle.state().get("operation", {})
            if isinstance(operation, dict) and operation.get("status") == "running":
                self.sniper.stop()
                raise SniperError("钱包组刚开始归集/轮换，本次 ARM 已取消")
        if "x" in set(getattr(self.sniper, "signal_sources", ("x",))):
            self._start_x_stream()
            self._start_twitterapi_io_stream()
        self._trigger.set()
        return result

    def stop_sniper(self) -> dict[str, Any]:
        # Keep wallet lifecycle operations outside the window between clearing
        # ``armed`` and the sniper's shared-wallet broadcast barrier completing.
        # Otherwise an automatic rotation could observe wallet-01 as available
        # while its final approval/buy is still leaving the process.
        with self._ingest_lock:
            result = self.sniper.stop()
        self._stop_x_stream()
        self._stop_twitterapi_io_stream()
        self._start_twitterapi_io_cleanup()
        return result

    def preheat_sniper(self) -> dict[str, Any]:
        return self.sniper.preheat()

    def submit_sniper_buy(self, token_address: str) -> dict[str, Any]:
        return self.sniper.submit_manual(token_address)

    def select_sniper_profile(self, profile_id: str) -> dict[str, Any]:
        return self.sniper.select_profile(profile_id)

    def confirm_noxa_factory(
        self,
        address: str,
        *,
        confirmed: bool,
    ) -> dict[str, Any]:
        return self.sniper.confirm_noxa_factory(
            address,
            confirmed=confirmed,
        )

    def submit_noxa_candidate(self, token_address: str) -> dict[str, Any]:
        return self.sniper.submit_noxa_candidate(token_address)

    def update_sniper_settings(
        self,
        *,
        amount_in_raw: int,
        min_amount_out_raw: int,
        session_spend_limit_raw: int,
    ) -> dict[str, Any]:
        return self.sniper.update_settings(
            amount_in_raw=amount_in_raw,
            min_amount_out_raw=min_amount_out_raw,
            session_spend_limit_raw=session_spend_limit_raw,
        )

    def nft_mint_status(self) -> dict[str, Any]:
        engine_states = {
            profile_id: engine.status()
            for profile_id, engine in getattr(
                self,
                "nft_mints",
                {self.nft_mint.profile.profile_id: self.nft_mint},
            ).items()
        }
        portfolio_states = {
            profile_id: engine_states[profile_id]
            for profile_id in NFT_MINT_PORTFOLIO_PROFILE_IDS
            if profile_id in engine_states
        }
        armed_projects = [
            profile_id
            for profile_id, value in portfolio_states.items()
            if bool(value.get("armed"))
        ]
        active_plan = self._nft_portfolio_plans.get(
            self._active_nft_portfolio_digest
        )
        active_plan = (
            json.loads(json.dumps(active_plan))
            if active_plan is not None and armed_projects
            else None
        )
        orders = self.store.nft_mint_orders(limit=500)
        mint = {
            "profile": engine_states[
                self.nft_mint.profile.profile_id
            ]["profile"],
            "profiles": [
                NFT_MINT_PROFILES[profile_id].public_dict()
                for profile_id in NFT_MINT_PORTFOLIO_PROFILE_IDS
            ],
            "projects": portfolio_states,
            "armed": bool(armed_projects),
            "armed_projects": armed_projects,
            "state": "armed" if armed_projects else "idle",
            "plan": active_plan,
            "plan_digest": (
                self._active_nft_portfolio_digest if armed_projects else ""
            ),
            "confirmation_phrase": NFT_MINT_PORTFOLIO_CONFIRMATION,
            "live_confirmation_configured": bool(
                self.settings.nft_mint_live_confirmed
            ),
            "rpc": engine_states[self.nft_mint.profile.profile_id].get(
                "rpc",
                {},
            ),
            "active_executions": sum(
                int(value.get("active_executions", 0))
                for value in portfolio_states.values()
            ),
            "error": next(
                (
                    str(value.get("error"))
                    for value in portfolio_states.values()
                    if value.get("error")
                ),
                "",
            ),
        }
        return {
            "mint": mint,
            "orders": orders,
            "wallet_groups": self.wallet_lifecycle.state(),
            "wallet_pool": self.wallet_pool.state(),
        }

    def _assert_nft_prepare_ready(self) -> None:
        if self._automation_enabled:
            raise NftMintError(
                "stop the master automation before preparing an NFT mint"
            )
        if self.sniper.armed:
            raise NftMintError(
                "stop the token sniper before preparing an NFT mint"
            )

    def preview_nft_mint(
        self,
        wallet_slots: list[str],
        quantity_per_wallet: int,
        gas_limit: Any | None = None,
        gas_price_multiplier: Any | None = None,
    ) -> dict[str, Any]:
        self._assert_nft_prepare_ready()
        plan = self.nft_mint.preview(
            wallet_slots,
            quantity_per_wallet,
            gas_limit,
            gas_price_multiplier,
        )
        return {"plan": plan, **self.nft_mint_status()}

    def preview_nft_mint_portfolio(
        self,
        projects: list[dict[str, Any]],
        gas_limit: Any | None = None,
        gas_price_multiplier: Any | None = None,
    ) -> dict[str, Any]:
        self._assert_nft_prepare_ready()
        if not projects:
            raise ValueError("select at least one NFT project")
        if len(projects) > len(NFT_MINT_PORTFOLIO_PROFILE_IDS):
            raise ValueError("too many NFT projects")
        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in projects:
            if not isinstance(item, dict):
                raise ValueError("each NFT project must be an object")
            profile_id = str(
                item.get("profile_id", item.get("project_id", ""))
            ).strip()
            if profile_id not in NFT_MINT_PORTFOLIO_PROFILE_IDS:
                raise ValueError(f"unknown NFT project: {profile_id}")
            if profile_id in seen:
                raise ValueError(f"duplicate NFT project: {profile_id}")
            seen.add(profile_id)
            raw_slots = item.get("wallet_slots")
            if not isinstance(raw_slots, list) or not all(
                isinstance(slot, str) for slot in raw_slots
            ):
                raise ValueError(
                    f"{profile_id} wallet_slots must be an array"
                )
            normalized.append(
                {
                    "profile_id": profile_id,
                    "wallet_slots": [
                        str(slot).strip() for slot in raw_slots
                    ],
                    "quantity_per_wallet": int(
                        item.get("quantity_per_wallet", 0)
                    ),
                }
            )

        def build(item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
            profile_id = str(item["profile_id"])
            engine = self.nft_mints[profile_id]
            return (
                profile_id,
                engine.preview(
                    item["wallet_slots"],
                    int(item["quantity_per_wallet"]),
                    gas_limit,
                    gas_price_multiplier,
                ),
            )

        project_plans: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(
            max_workers=min(4, len(normalized))
        ) as executor:
            futures = [executor.submit(build, item) for item in normalized]
            for future in as_completed(futures):
                profile_id, project_plan = future.result()
                project_plans[profile_id] = project_plan
        ordered_plans = sorted(
            project_plans.values(),
            key=lambda value: (
                int(value.get("profile", {}).get("sale_start", 0)),
                str(value.get("profile", {}).get("profile_id", "")),
            ),
        )
        digest_payload = {
            "version": 1,
            "projects": [
                {
                    "profile_id": str(
                        plan.get("profile", {}).get("profile_id", "")
                    ),
                    "plan_digest": str(plan.get("plan_digest", "")),
                }
                for plan in ordered_plans
            ],
        }
        digest = "0x" + hashlib.sha256(
            json.dumps(
                digest_payload,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        aggregate = {
            **digest_payload,
            "plan_digest": digest,
            "created_at": max(
                int(plan.get("created_at", 0)) for plan in ordered_plans
            ),
            "expires_at": min(
                int(plan.get("expires_at", 0)) for plan in ordered_plans
            ),
            "projects": ordered_plans,
            "project_count": len(ordered_plans),
            "wallet_tasks": sum(
                int(plan.get("wallet_count", 0)) for plan in ordered_plans
            ),
            "unique_wallets": len(
                {
                    str(wallet.get("address", "")).lower()
                    for plan in ordered_plans
                    for wallet in plan.get("wallets", [])
                    if wallet.get("address")
                }
            ),
            "total_quantity": sum(
                int(plan.get("total_quantity", 0))
                for plan in ordered_plans
            ),
            "total_value_wei": str(
                sum(
                    int(plan.get("total_value_wei", 0))
                    for plan in ordered_plans
                )
            ),
            "total_worst_case_wei": str(
                sum(
                    int(plan.get("total_worst_case_wei", 0))
                    for plan in ordered_plans
                )
            ),
            "underfunded_wallets": [
                {
                    "profile_id": str(
                        plan.get("profile", {}).get("profile_id", "")
                    ),
                    "slot": str(slot),
                }
                for plan in ordered_plans
                for slot in plan.get("underfunded_wallets", [])
            ],
            "gas_limit": int(ordered_plans[0].get("gas_limit", 0)),
            "gas_price_multiplier": int(
                ordered_plans[0].get("gas_price_multiplier", 0)
            ),
            "dry_run": True,
            "keyfiles_opened": False,
            "signed": False,
            "broadcast": False,
        }
        with self._control_lock:
            self._nft_portfolio_plans[digest] = json.loads(
                json.dumps(aggregate)
            )
            if len(self._nft_portfolio_plans) > 20:
                oldest = min(
                    self._nft_portfolio_plans,
                    key=lambda key: int(
                        self._nft_portfolio_plans[key].get("created_at", 0)
                    ),
                )
                self._nft_portfolio_plans.pop(oldest, None)
        return {"plan": aggregate, **self.nft_mint_status()}

    def arm_nft_mint(
        self,
        plan_digest: str,
        confirmation: str,
    ) -> dict[str, Any]:
        with self._ingest_lock:
            if self._automation_enabled:
                raise NftMintError(
                    "stop the master automation before arming NFT Mint"
                )
            if self.sniper.armed:
                raise NftMintError(
                    "stop the token sniper before arming NFT Mint"
                )
            operation = self.wallet_lifecycle.state().get("operation", {})
            if (
                isinstance(operation, dict)
                and operation.get("status") == "running"
            ):
                raise NftMintError(
                    "wallet funding/sweep/rotation is running; wait before arming"
                )
            digest = str(plan_digest).strip().lower()
            portfolio = self._nft_portfolio_plans.get(digest)
            if portfolio is None:
                self.nft_mint.arm(digest, confirmation)
                return self.nft_mint_status()
            if confirmation != NFT_MINT_PORTFOLIO_CONFIRMATION:
                raise NftMintError(
                    "confirmation phrase must be exactly "
                    f"{NFT_MINT_PORTFOLIO_CONFIRMATION}"
                )
            if (
                self._nft_mint_any_armed()
                and digest != self._active_nft_portfolio_digest
            ):
                raise NftMintError(
                    "another NFT mint portfolio is already armed"
                )
            project_refs = [
                {
                    "profile_id": str(
                        plan.get("profile", {}).get("profile_id", "")
                    ),
                    "plan_digest": str(plan.get("plan_digest", "")),
                    "sale_start": int(
                        plan.get("profile", {}).get("sale_start", 0)
                    ),
                }
                for plan in portfolio.get("projects", [])
            ]
            for ref in project_refs:
                self.nft_mints[ref["profile_id"]].validate_plan(
                    ref["plan_digest"]
                )
            armed: list[NftMintEngine] = []
            try:
                # Arm the nearest/open sale last. If an earlier arm fails,
                # no immediately executable campaign has been released.
                for ref in sorted(
                    project_refs,
                    key=lambda value: int(value["sale_start"]),
                    reverse=True,
                ):
                    engine = self.nft_mints[ref["profile_id"]]
                    engine.arm(
                        ref["plan_digest"],
                        engine.profile.arm_confirmation,
                    )
                    armed.append(engine)
            except Exception:
                for engine in reversed(armed):
                    engine.disarm()
                raise
            self._active_nft_portfolio_digest = digest
        return self.nft_mint_status()

    def disarm_nft_mint(self) -> dict[str, Any]:
        with self._ingest_lock:
            for engine in self._nft_mint_engines():
                engine.disarm()
            self._active_nft_portfolio_digest = ""
        return self.nft_mint_status()

    def refresh_wallet_balances(self, group_id: str | None = None) -> bool:
        return self.wallet_lifecycle.trigger_refresh(group_id)

    def fund_active_wallet_group(self) -> dict[str, Any]:
        with self._control_lock:
            if self._automation_enabled:
                raise WalletLifecycleError(
                    "stop the master switch before funding a wallet group"
                )
            if bool(getattr(self, "sniper", None) and self.sniper.armed):
                raise WalletLifecycleError(
                    "stop the sniper before funding a wallet group"
                )
            if self._nft_mint_any_busy():
                raise WalletLifecycleError(
                    "disarm NFT Mint before funding a wallet group"
                )
            if self._broadcast_in_flight_count:
                raise WalletLifecycleError("a launch broadcast is still in flight")
            with self._ingest_lock:
                result = self.wallet_lifecycle.prepare_active_group_for_start()
                self._sync_wallet_activity()
                self._refresh_master_readiness(prepare_wallets=False)
            result["master_enabled"] = False
            return result

    def sweep_wallet_group(self, group_id: str) -> dict[str, Any]:
        if self._nft_mint_any_busy():
            raise WalletLifecycleError(
                "NFT Mint is armed; disarm it before sweeping wallets"
            )
        if bool(getattr(self, "sniper", None) and self.sniper.armed):
            raise WalletLifecycleError(
                "极速狙击已 ARM；请先 STOP，避免归集钱包 1 时产生 nonce 冲突"
            )
        try:
            self.set_master_enabled(False)
            result = self.wallet_lifecycle.request_sweep(group_id)
            result["master_enabled"] = False
            return result
        except WalletLifecycleError:
            raise

    def state(self) -> dict[str, Any]:
        x_stream = self.x_stream.state()
        x_stream["enabled"] = self._social_sources_required()
        x_stream["thread_alive"] = bool(
            self._x_thread and self._x_thread.is_alive()
        )
        twitterapi_io_stream = self.twitterapi_io_stream.state()
        twitterapi_io_stream["enabled"] = self._social_sources_required()
        twitterapi_io_stream["thread_alive"] = bool(
            self._twitterapi_io_thread
            and self._twitterapi_io_thread.is_alive()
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
        pons_copy = self.pons_copy.state(
            enabled=(
                self._automation_enabled
                and self.settings.pons_copy_enabled
            ),
            thread_alive=bool(
                self._pons_copy_thread
                and self._pons_copy_thread.is_alive()
            ),
        )
        pons_copy["queued_jobs"] = self._pons_copy_queued
        pons_copy["error"] = self._pons_copy_error or pons_copy["last_error"]
        master = {
            "enabled": self._automation_enabled,
            "ready": self._master_ready,
            "broadcast_in_flight": self._broadcast_in_flight_count > 0,
            "broadcasts_in_flight": self._broadcast_in_flight_count,
            "error": self._automation_error or self._master_error,
        }
        return {
            "running": bool(self._thread and self._thread.is_alive()),
            "collecting": self._run_lock.locked(),
            "last_run": self._last_run or self.store.runtime().get("last_run", {}),
            "tikhub_configured": bool(self.settings.tikhub_api_key),
            "x_stream": x_stream,
            "twitterapi_io_stream": twitterapi_io_stream,
            "publisher": publisher,
            "portal_copy": portal_copy,
            "pons_copy": pons_copy,
            "master": master,
            "automation": {
                "enabled": self._automation_enabled,
                "error": self._automation_error,
                "queued_jobs": self._automation_queued,
                "publisher_error": self._publisher_error,
                "publisher_workers": len(self._publisher_threads),
                "publisher_workers_alive": sum(
                    thread.is_alive() for thread in self._publisher_threads
                ),
            },
            "wallet_pool": self.wallet_pool.state(),
            "wallet_groups": self.wallet_lifecycle.state(),
            "sniper": self.sniper.status(),
            "nft_mint": self.nft_mint_status()["mint"],
            "launch_radar": self.launch_radar_status(limit=20),
        }
