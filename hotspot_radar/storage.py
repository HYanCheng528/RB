from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

from .config import DetectionRules
from .launch_radar import EVM_ADDRESS_RE, LaunchRadarProject
from .models import Candidate, MediaAsset, SocialPost
from .vision import fingerprints_similar


LAUNCH_RETRY_DELAYS_SECONDS = (5, 15, 45, 120, 300)


def _decimal_text(
    value: Any,
    *,
    field: str,
    minimum: int = 0,
    allow_empty: bool = False,
) -> str:
    raw = str(value).strip()
    if allow_empty and not raw:
        return ""
    try:
        parsed = int(raw, 16) if raw.lower().startswith("0x") else int(raw, 10)
    except ValueError as exc:
        raise ValueError(f"{field} must be an integer") from exc
    if parsed < minimum:
        raise ValueError(f"{field} must be at least {minimum}")
    return str(parsed)


class HotspotStore:
    def __init__(self, path: str) -> None:
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._initialize()

    def _connection(self) -> sqlite3.Connection:
        connection = getattr(self._local, "connection", None)
        if connection is None:
            connection = sqlite3.connect(self.path, timeout=20)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA foreign_keys=ON")
            self._local.connection = connection
        return connection

    def _initialize(self) -> None:
        connection = self._connection()
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS posts (
                post_id TEXT PRIMARY KEY,
                author TEXT NOT NULL,
                text TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                first_seen_at INTEGER NOT NULL,
                last_seen_at INTEGER NOT NULL,
                url TEXT NOT NULL,
                media_json TEXT NOT NULL,
                hashtags_json TEXT NOT NULL,
                likes INTEGER NOT NULL,
                reposts INTEGER NOT NULL,
                replies INTEGER NOT NULL,
                quotes INTEGER NOT NULL,
                views INTEGER NOT NULL,
                is_reply INTEGER NOT NULL,
                is_repost INTEGER NOT NULL,
                burst_until INTEGER NOT NULL DEFAULT 0,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_posts_created
                ON posts(created_at DESC);

            CREATE TABLE IF NOT EXISTS candidates (
                candidate_id TEXT PRIMARY KEY,
                state TEXT NOT NULL,
                first_seen_at INTEGER NOT NULL,
                last_seen_at INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                action_at INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_candidates_state_seen
                ON candidates(state, last_seen_at DESC);

            CREATE TABLE IF NOT EXISTS launch_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id TEXT NOT NULL UNIQUE,
                created_at INTEGER NOT NULL,
                status TEXT NOT NULL,
                proposal_json TEXT NOT NULL,
                FOREIGN KEY(candidate_id) REFERENCES candidates(candidate_id)
            );

            CREATE TABLE IF NOT EXISTS launch_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                variant_id TEXT NOT NULL UNIQUE,
                candidate_id TEXT NOT NULL,
                variant_index INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                scheduled_at INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                proposal_json TEXT NOT NULL,
                tx_hash TEXT NOT NULL DEFAULT '',
                token_address TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(candidate_id) REFERENCES candidates(candidate_id)
            );
            CREATE INDEX IF NOT EXISTS idx_launch_jobs_candidate
                ON launch_jobs(candidate_id, variant_index);

            CREATE TABLE IF NOT EXISTS sniper_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token_address TEXT NOT NULL,
                source TEXT NOT NULL,
                source_post_id TEXT NOT NULL DEFAULT '',
                source_author TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT NOT NULL DEFAULT '',
                wallet_slot TEXT NOT NULL DEFAULT 'wallet-01',
                status TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                amount_in_wei TEXT NOT NULL DEFAULT '0',
                min_amount_out_wei TEXT NOT NULL DEFAULT '1',
                expected_amount_out_wei TEXT NOT NULL DEFAULT '0',
                amount_out_wei TEXT NOT NULL DEFAULT '0',
                pool_address TEXT NOT NULL DEFAULT '',
                pool_kind TEXT NOT NULL DEFAULT '',
                router_address TEXT NOT NULL DEFAULT '',
                nonce TEXT NOT NULL DEFAULT '',
                tx_hash TEXT NOT NULL DEFAULT '',
                block_number TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_sniper_orders_status_created
                ON sniper_orders(status, created_at DESC, id DESC);
            CREATE INDEX IF NOT EXISTS idx_sniper_orders_token_created
                ON sniper_orders(token_address, created_at DESC, id DESC);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_sniper_orders_idempotency
                ON sniper_orders(idempotency_key)
                WHERE idempotency_key != '';
            CREATE UNIQUE INDEX IF NOT EXISTS idx_sniper_orders_source_post
                ON sniper_orders(source, source_post_id, token_address)
                WHERE source_post_id != '';

            CREATE TABLE IF NOT EXISTS nft_mint_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_id TEXT NOT NULL,
                wallet_slot TEXT NOT NULL,
                wallet_address TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                value_wei TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                nonce TEXT NOT NULL DEFAULT '',
                expected_hash TEXT NOT NULL DEFAULT '',
                tx_hash TEXT NOT NULL DEFAULT '',
                block_number TEXT NOT NULL DEFAULT '',
                gas_used TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                metadata_json TEXT NOT NULL DEFAULT '{}',
                UNIQUE(campaign_id, wallet_slot)
            );
            CREATE INDEX IF NOT EXISTS idx_nft_mint_orders_status_created
                ON nft_mint_orders(status, created_at DESC, id DESC);
            CREATE INDEX IF NOT EXISTS idx_nft_mint_orders_wallet_created
                ON nft_mint_orders(wallet_slot, created_at DESC, id DESC);

            CREATE TABLE IF NOT EXISTS launch_radar_projects (
                project_id TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'new',
                score INTEGER NOT NULL DEFAULT 0,
                first_seen_at INTEGER NOT NULL,
                last_seen_at INTEGER NOT NULL,
                prepared_at INTEGER NOT NULL DEFAULT 0,
                ignored_at INTEGER NOT NULL DEFAULT 0,
                notified_at INTEGER NOT NULL DEFAULT 0,
                payload_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_launch_radar_status_seen
                ON launch_radar_projects(
                    status, last_seen_at DESC
                );
            CREATE INDEX IF NOT EXISTS idx_launch_radar_last_seen
                ON launch_radar_projects(last_seen_at DESC);

            CREATE TABLE IF NOT EXISTS wallet_launch_ledger (
                job_id INTEGER PRIMARY KEY,
                wallet_slot TEXT NOT NULL,
                wallet_address TEXT NOT NULL,
                confirmed_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_wallet_launch_ledger_address
                ON wallet_launch_ledger(wallet_address, confirmed_at);
            CREATE TABLE IF NOT EXISTS runtime (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        post_columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(posts)")
        }
        if "metadata_json" not in post_columns:
            connection.execute(
                "ALTER TABLE posts ADD COLUMN metadata_json "
                "TEXT NOT NULL DEFAULT '{}'"
            )
        launch_radar_columns = {
            str(row["name"])
            for row in connection.execute(
                "PRAGMA table_info(launch_radar_projects)"
            )
        }
        if "notified_at" not in launch_radar_columns:
            connection.execute(
                "ALTER TABLE launch_radar_projects ADD COLUMN "
                "notified_at INTEGER NOT NULL DEFAULT 0"
            )
            # The notification feature is being introduced after the radar
            # already has history. Treat those rows as the delivery baseline
            # so a restart cannot dump the entire historical backlog into
            # PushPlus. Projects first inserted after this migration retain
            # the table default of zero and remain eligible.
            connection.execute(
                "UPDATE launch_radar_projects SET notified_at = ? "
                "WHERE notified_at = 0",
                (int(time.time()),),
            )
        connection.execute("DROP INDEX IF EXISTS idx_launch_radar_status_score")
        connection.execute(
            "UPDATE launch_radar_projects SET score = 0 WHERE score <> 0"
        )
        connection.execute("DROP INDEX IF EXISTS idx_launch_radar_notification")
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_launch_radar_notification "
            "ON launch_radar_projects(status, notified_at, last_seen_at DESC)"
        )
        launch_job_columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(launch_jobs)")
        }
        launch_job_migrations = {
            "scheduled_at": "INTEGER NOT NULL DEFAULT 0",
            "updated_at": "INTEGER NOT NULL DEFAULT 0",
            "attempt_count": "INTEGER NOT NULL DEFAULT 0",
            "tx_hash": "TEXT NOT NULL DEFAULT ''",
            "token_address": "TEXT NOT NULL DEFAULT ''",
            "error": "TEXT NOT NULL DEFAULT ''",
        }
        for name, declaration in launch_job_migrations.items():
            if name not in launch_job_columns:
                connection.execute(
                    f"ALTER TABLE launch_jobs ADD COLUMN {name} {declaration}"
                )
        connection.execute(
            "UPDATE launch_jobs SET scheduled_at = created_at "
            "WHERE scheduled_at = 0"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_launch_jobs_due "
            "ON launch_jobs(status, scheduled_at, id)"
        )
        connection.execute(
            "INSERT OR IGNORE INTO wallet_launch_ledger "
            "(job_id, wallet_slot, wallet_address, confirmed_at) "
            "SELECT id, "
            "COALESCE(json_extract(proposal_json, '$.wallet_slot'), ''), "
            "LOWER(COALESCE(json_extract(proposal_json, '$.wallet_address'), '')), "
            "updated_at FROM launch_jobs WHERE status = 'confirmed' "
            "AND COALESCE(json_extract(proposal_json, '$.wallet_address'), '') != ''"
        )
        self._purge_obsolete_chain_monitor_data(connection)
        connection.commit()

    @staticmethod
    def _purge_obsolete_chain_monitor_data(
        connection: sqlite3.Connection,
    ) -> None:
        def obsolete(source_kind: str, source_channel: str) -> bool:
            channel = source_channel.lower()
            if source_kind.lower() == "portal" and channel == "portal_copy":
                return False
            if source_kind.lower() == "pons" and channel == "pons_copy":
                return False
            return (
                source_kind.lower() != "x"
                or channel == "portal_launch"
                or channel.endswith("_launch")
                or channel.startswith("launchpad:")
            )

        stale_posts: list[str] = []
        for row in connection.execute("SELECT post_id, metadata_json FROM posts"):
            try:
                metadata = json.loads(row["metadata_json"] or "{}")
            except json.JSONDecodeError:
                metadata = {}
            if obsolete(
                str(metadata.get("source_kind", "x")),
                str(metadata.get("source_channel", "discovery")),
            ):
                stale_posts.append(str(row["post_id"]))

        stale_candidates: list[str] = []
        for row in connection.execute(
            "SELECT candidate_id, payload_json FROM candidates"
        ):
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except json.JSONDecodeError:
                payload = {}
            posts = payload.get("source_posts", [])
            reasons = {str(value).lower() for value in payload.get("reasons", [])}
            if "portal_launch" in reasons or any(
                obsolete(
                    str(post.get("source_kind", "x")),
                    str(post.get("source_channel", "discovery")),
                )
                for post in posts
                if isinstance(post, dict)
            ):
                stale_candidates.append(str(row["candidate_id"]))

        if stale_candidates:
            placeholders = ",".join("?" for _ in stale_candidates)
            connection.execute(
                f"DELETE FROM launch_jobs WHERE candidate_id IN ({placeholders})",
                stale_candidates,
            )
            connection.execute(
                f"DELETE FROM launch_outbox WHERE candidate_id IN ({placeholders})",
                stale_candidates,
            )
            connection.execute(
                f"DELETE FROM candidates WHERE candidate_id IN ({placeholders})",
                stale_candidates,
            )
        if stale_posts:
            placeholders = ",".join("?" for _ in stale_posts)
            connection.execute(
                f"DELETE FROM posts WHERE post_id IN ({placeholders})",
                stale_posts,
            )

    def upsert_posts(
        self,
        posts: Iterable[SocialPost],
        rules: DetectionRules,
    ) -> list[SocialPost]:
        connection = self._connection()
        result: list[SocialPost] = []
        for post in posts:
            previous = connection.execute(
                "SELECT reposts, quotes, last_seen_at, burst_until "
                "FROM posts WHERE post_id = ?",
                (post.post_id,),
            ).fetchone()
            burst_until = int(previous["burst_until"]) if previous else 0
            burst = False
            if previous:
                elapsed = max(1, post.fetched_at - int(previous["last_seen_at"]))
                delta = max(0, post.reposts - int(previous["reposts"])) + max(
                    0, post.quotes - int(previous["quotes"])
                )
                if (
                    elapsed <= rules.engagement_window_seconds
                    and delta >= rules.engagement_repost_quote_delta
                ):
                    burst = True
                    burst_until = post.fetched_at + rules.engagement_window_seconds
                elif burst_until >= post.fetched_at:
                    burst = True
            updated = replace(post, engagement_burst=burst)
            result.append(updated)
            metadata = {
                "source_kind": updated.source_kind,
                "source_channel": updated.source_channel,
                "media_assets": [
                    item.public_dict() for item in updated.media_assets
                ],
                "event_type": updated.event_type,
                "conversation_id": updated.conversation_id,
                "referenced_post_id": updated.referenced_post_id,
                "referenced_author": updated.referenced_author,
                "referenced_text": updated.referenced_text,
                "referenced_url": updated.referenced_url,
                "referenced_media_urls": list(updated.referenced_media_urls),
                "referenced_media_assets": [
                    item.public_dict() for item in updated.referenced_media_assets
                ],
                "referenced_created_at": updated.referenced_created_at,
                "referenced_likes": updated.referenced_likes,
                "referenced_reposts": updated.referenced_reposts,
                "referenced_replies": updated.referenced_replies,
                "referenced_quotes": updated.referenced_quotes,
                "referenced_views": updated.referenced_views,
                "mentions": list(updated.mentions),
                "expanded_urls": list(updated.expanded_urls),
                "matched_rule_tags": list(updated.matched_rule_tags),
                "author_id": updated.author_id,
                "token_address": updated.token_address,
                "creator_address": updated.creator_address,
                "tx_hash": updated.tx_hash,
            }
            connection.execute(
                """
                INSERT INTO posts (
                    post_id, author, text, created_at, first_seen_at, last_seen_at,
                    url, media_json, hashtags_json, likes, reposts, replies,
                    quotes, views, is_reply, is_repost, burst_until, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(post_id) DO UPDATE SET
                    author = excluded.author,
                    text = excluded.text,
                    created_at = excluded.created_at,
                    last_seen_at = excluded.last_seen_at,
                    url = excluded.url,
                    media_json = excluded.media_json,
                    hashtags_json = excluded.hashtags_json,
                    likes = excluded.likes,
                    reposts = excluded.reposts,
                    replies = excluded.replies,
                    quotes = excluded.quotes,
                    views = excluded.views,
                    is_reply = excluded.is_reply,
                    is_repost = excluded.is_repost,
                    burst_until = excluded.burst_until,
                    metadata_json = excluded.metadata_json
                """,
                (
                    updated.post_id,
                    updated.author,
                    updated.text,
                    updated.created_at,
                    updated.fetched_at,
                    updated.fetched_at,
                    updated.url,
                    json.dumps(updated.media_urls),
                    json.dumps(updated.hashtags),
                    updated.likes,
                    updated.reposts,
                    updated.replies,
                    updated.quotes,
                    updated.views,
                    int(updated.is_reply),
                    int(updated.is_repost),
                    burst_until,
                    json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
                ),
            )
        connection.commit()
        return result

    @staticmethod
    def _post_from_row(row: sqlite3.Row, now: int) -> SocialPost:
        metadata: dict[str, Any] = {}
        if "metadata_json" in row.keys():
            try:
                value = json.loads(row["metadata_json"] or "{}")
                metadata = value if isinstance(value, dict) else {}
            except json.JSONDecodeError:
                metadata = {}
        return SocialPost(
            post_id=row["post_id"],
            author=row["author"],
            text=row["text"],
            created_at=int(row["created_at"]),
            fetched_at=int(row["first_seen_at"]),
            url=row["url"],
            media_urls=tuple(json.loads(row["media_json"])),
            media_assets=tuple(
                MediaAsset.from_mapping(item)
                for item in metadata.get("media_assets", [])
            ),
            hashtags=tuple(json.loads(row["hashtags_json"])),
            likes=int(row["likes"]),
            reposts=int(row["reposts"]),
            replies=int(row["replies"]),
            quotes=int(row["quotes"]),
            views=int(row["views"]),
            is_reply=bool(row["is_reply"]),
            is_repost=bool(row["is_repost"]),
            engagement_burst=int(row["burst_until"]) >= now,
            source_kind=str(metadata.get("source_kind", "x")),
            source_channel=str(metadata.get("source_channel", "discovery")),
            event_type=str(metadata.get("event_type", "post")),
            conversation_id=str(metadata.get("conversation_id", "")),
            referenced_post_id=str(metadata.get("referenced_post_id", "")),
            referenced_author=str(metadata.get("referenced_author", "")),
            referenced_text=str(metadata.get("referenced_text", "")),
            referenced_url=str(metadata.get("referenced_url", "")),
            referenced_media_urls=tuple(
                str(item) for item in metadata.get("referenced_media_urls", [])
            ),
            referenced_media_assets=tuple(
                MediaAsset.from_mapping(item)
                for item in metadata.get("referenced_media_assets", [])
            ),
            referenced_created_at=int(metadata.get("referenced_created_at", 0) or 0),
            referenced_likes=int(metadata.get("referenced_likes", 0) or 0),
            referenced_reposts=int(metadata.get("referenced_reposts", 0) or 0),
            referenced_replies=int(metadata.get("referenced_replies", 0) or 0),
            referenced_quotes=int(metadata.get("referenced_quotes", 0) or 0),
            referenced_views=int(metadata.get("referenced_views", 0) or 0),
            mentions=tuple(str(item) for item in metadata.get("mentions", [])),
            expanded_urls=tuple(
                str(item) for item in metadata.get("expanded_urls", [])
            ),
            matched_rule_tags=tuple(
                str(item) for item in metadata.get("matched_rule_tags", [])
            ),
            author_id=str(metadata.get("author_id", "")),
            token_address=str(metadata.get("token_address", "")),
            creator_address=str(metadata.get("creator_address", "")),
            tx_hash=str(metadata.get("tx_hash", "")),
        )

    def recent_posts(self, since: int, limit: int = 500) -> list[SocialPost]:
        now = int(time.time())
        rows = self._connection().execute(
            "SELECT * FROM posts WHERE created_at >= ? "
            "ORDER BY created_at DESC LIMIT ?",
            (since, limit),
        )
        return [self._post_from_row(row, now) for row in rows]

    def upsert_candidates(self, candidates: Iterable[Candidate]) -> None:
        connection = self._connection()
        for candidate in candidates:
            existing = connection.execute(
                "SELECT state, payload_json FROM candidates WHERE candidate_id = ?",
                (candidate.candidate_id,),
            ).fetchone()
            state = candidate.state
            existing_payload = (
                json.loads(str(existing["payload_json"])) if existing else {}
            )
            payload = candidate.public_dict()
            spread_authors = {
                str(author).lower()
                for source in (
                    existing_payload.get("spread_authors", []),
                    (
                        post.get("author", "")
                        for post in existing_payload.get("source_posts", [])
                    ),
                    (post.author for post in candidate.source_posts),
                )
                for author in source
                if str(author)
            }
            payload["spread_authors"] = sorted(spread_authors)
            if existing and existing["state"] in {
                "approved",
                "rejected",
                "queued",
                "published",
                "failed",
            }:
                existing_payload["spread_authors"] = sorted(spread_authors)
                connection.execute(
                    "UPDATE candidates SET last_seen_at = ?, payload_json = ? "
                    "WHERE candidate_id = ?",
                    (
                        candidate.last_seen_at,
                        json.dumps(
                            existing_payload,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        candidate.candidate_id,
                    ),
                )
                continue
            if existing and existing["state"] == "ready" and state == "ignored":
                existing_payload["spread_authors"] = sorted(spread_authors)
                connection.execute(
                    "UPDATE candidates SET last_seen_at = MAX(last_seen_at, ?), "
                    "payload_json = ? WHERE candidate_id = ?",
                    (
                        candidate.last_seen_at,
                        json.dumps(
                            existing_payload,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        candidate.candidate_id,
                    ),
                )
                continue
            payload["state"] = state
            connection.execute(
                """
                INSERT INTO candidates (
                    candidate_id, state, first_seen_at, last_seen_at, payload_json
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(candidate_id) DO UPDATE SET
                    state = excluded.state,
                    last_seen_at = excluded.last_seen_at,
                    payload_json = excluded.payload_json
                """,
                (
                    candidate.candidate_id,
                    state,
                    candidate.first_seen_at,
                    candidate.last_seen_at,
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                ),
            )
        connection.commit()

    def candidates(
        self,
        state: str | None = None,
        limit: int = 200,
        since: int = 0,
    ) -> list[dict[str, Any]]:
        connection = self._connection()
        if state:
            rows = connection.execute(
                "SELECT state, payload_json, action_at FROM candidates "
                "WHERE state = ? AND last_seen_at >= ? "
                "ORDER BY last_seen_at DESC LIMIT ?",
                (state, since, limit),
            )
        else:
            rows = connection.execute(
                "SELECT state, payload_json, action_at FROM candidates "
                "WHERE last_seen_at >= ? "
                "ORDER BY CASE state WHEN 'ready' THEN 0 "
                "WHEN 'approved' THEN 1 ELSE 2 END, "
                "last_seen_at DESC LIMIT ?",
                (since, limit),
            )
        result = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            payload["state"] = row["state"]
            payload["action_at"] = row["action_at"]
            result.append(payload)
        return result

    def candidate(self, candidate_id: str) -> dict[str, Any] | None:
        row = self._connection().execute(
            "SELECT state, payload_json, action_at FROM candidates "
            "WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()
        if not row:
            return None
        payload = json.loads(row["payload_json"])
        payload["state"] = row["state"]
        payload["action_at"] = row["action_at"]
        return payload

    @staticmethod
    def _launch_radar_project_from_row(
        row: sqlite3.Row,
    ) -> dict[str, Any]:
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except json.JSONDecodeError:
            payload = {}
        project_id = str(row["project_id"])
        payload["project_id"] = project_id
        payload["id"] = project_id
        payload["status"] = str(row["status"])
        payload["state"] = str(row["status"])
        payload["score"] = int(row["score"])
        payload["first_seen_at"] = int(row["first_seen_at"])
        payload["last_seen_at"] = int(row["last_seen_at"])
        payload["prepared_at"] = int(row["prepared_at"])
        payload["ignored_at"] = int(row["ignored_at"])
        payload["notified_at"] = int(row["notified_at"])
        return payload

    def upsert_launch_projects(
        self,
        projects: Iterable[LaunchRadarProject | dict[str, Any]],
    ) -> int:
        priority_rank = {
            "watch": 0,
            "normal": 1,
            "high": 2,
            "urgent": 3,
        }
        source_rank = {
            "discovery": 0,
            "third_party": 1,
            "important": 2,
            "official": 3,
        }

        def rows(value: Any) -> list[dict[str, Any]]:
            if not isinstance(value, (list, tuple)):
                return []
            return [dict(item) for item in value if isinstance(item, dict)]

        def source_key(source: dict[str, Any]) -> tuple[str, str, str]:
            return (
                str(source.get("provider", "")),
                str(source.get("post_id", "")),
                str(source.get("url") or source.get("post_url") or ""),
            )

        def source_event_at(source: dict[str, Any]) -> int:
            return int(
                source.get("source_posted_at")
                or source.get("created_at")
                or source.get("seen_at")
                or 0
            )

        def addresses(value: dict[str, Any]) -> tuple[str, ...]:
            raw = value.get("contract_addresses") or ()
            if isinstance(raw, str):
                raw = (raw,)
            candidates = list(raw) if isinstance(raw, (list, tuple)) else []
            candidates.extend(
                (
                    value.get("contract_address"),
                    value.get("token_address"),
                )
            )
            unique: dict[str, str] = {}
            for candidate in candidates:
                address = str(candidate or "").strip()
                if EVM_ADDRESS_RE.fullmatch(address):
                    unique.setdefault(address.lower(), address)
            return tuple(unique.values())

        def payload_event_at(value: dict[str, Any]) -> int:
            return int(
                value.get("source_posted_at")
                or value.get("created_at")
                or value.get("last_seen_at")
                or value.get("first_seen_at")
                or 0
            )

        def merge_key(value: dict[str, Any]) -> tuple[int, int]:
            return (
                priority_rank.get(
                    str(value.get("priority", "watch")).lower(),
                    0,
                ),
                payload_event_at(value),
            )

        connection = self._connection()
        changed = 0
        for item in projects:
            payload = (
                item.public_dict()
                if isinstance(item, LaunchRadarProject)
                else dict(item)
            )
            project_id = str(
                payload.get("project_id") or payload.get("id") or ""
            ).strip()
            if not project_id:
                raise ValueError("launch radar project_id is required")
            payload["score"] = 0
            first_seen_at = int(
                payload.get("first_seen_at")
                or payload.get("detected_at")
                or time.time()
            )
            last_seen_at = int(
                payload.get("last_seen_at") or first_seen_at
            )
            existing = connection.execute(
                "SELECT * FROM launch_radar_projects WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            status = str(existing["status"]) if existing else "new"
            prepared_at = int(existing["prepared_at"]) if existing else 0
            ignored_at = int(existing["ignored_at"]) if existing else 0
            notified_at = int(existing["notified_at"]) if existing else 0

            existing_payload: dict[str, Any] = {}
            if existing:
                try:
                    existing_payload = json.loads(
                        str(existing["payload_json"] or "{}")
                    )
                except json.JSONDecodeError:
                    existing_payload = {}
            merged = (
                {**existing_payload, **payload}
                if merge_key(payload) >= merge_key(existing_payload)
                else {**payload, **existing_payload}
            )

            existing_source_rows = rows(
                existing_payload.get("source_posts")
            ) + rows(existing_payload.get("sources"))
            incoming_source_rows = rows(
                payload.get("source_posts")
            ) + rows(payload.get("sources"))
            existing_source_keys = {
                source_key(source)
                for source in existing_source_rows
                if any(source_key(source))
            }
            existing_addresses = addresses(existing_payload)
            incoming_addresses = addresses(payload)
            incoming_kind = str(
                payload.get("source_kind", "")
            ).strip().lower()
            incoming_trusted_ca = bool(
                incoming_addresses
                and (
                    incoming_kind in {"official", "important"}
                    or any(
                        str(source.get("source_kind", "")).lower()
                        in {"official", "important"}
                        and addresses(source)
                        for source in incoming_source_rows
                    )
                )
            )
            new_source_evidence = any(
                any(source_key(source))
                and source_key(source) not in existing_source_keys
                for source in incoming_source_rows
            )
            new_address_evidence = bool(
                {
                    address.lower() for address in incoming_addresses
                }
                - {
                    address.lower() for address in existing_addresses
                }
            )
            new_trusted_ca_evidence = bool(
                existing
                and incoming_trusted_ca
                and (new_source_evidence or new_address_evidence)
            )
            reopen_ignored = bool(
                status == "ignored" and new_trusted_ca_evidence
            )
            if reopen_ignored:
                status = "new"
                ignored_at = 0
                notified_at = 0
                merged["reopened_reason"] = "new_trusted_ca_evidence"
                merged["reopened_at"] = last_seen_at
            elif (
                status in {"new", "prepared"}
                and new_trusted_ca_evidence
            ):
                notified_at = 0
                merged["notification_reset_reason"] = (
                    "new_trusted_ca_evidence"
                )
                merged["notification_reset_at"] = last_seen_at

            sources: dict[tuple[str, str, str], dict[str, Any]] = {}
            for source in (
                *existing_source_rows,
                *incoming_source_rows,
            ):
                key = source_key(source)
                if not any(key):
                    continue
                sources[key] = dict(source)
            source_rows = sorted(
                sources.values(),
                key=source_event_at,
                reverse=True,
            )[:20]
            merged["project_id"] = project_id
            merged["id"] = project_id
            merged["status"] = status
            merged["state"] = status
            merged["score"] = 0
            merged["first_seen_at"] = (
                min(first_seen_at, int(existing["first_seen_at"]))
                if existing
                else first_seen_at
            )
            merged["last_seen_at"] = (
                max(last_seen_at, int(existing["last_seen_at"]))
                if existing
                else last_seen_at
            )
            merged["prepared_at"] = prepared_at
            merged["ignored_at"] = ignored_at
            merged["source_posts"] = source_rows
            merged["sources"] = source_rows
            existing_risk_flags = existing_payload.get("risk_flags") or []
            current_risk_flags = payload.get("risk_flags") or []
            if isinstance(existing_risk_flags, str):
                existing_risk_flags = [existing_risk_flags]
            if isinstance(current_risk_flags, str):
                current_risk_flags = [current_risk_flags]
            merged["risk_flags"] = list(
                dict.fromkeys(
                    str(flag)
                    for flag in (*existing_risk_flags, *current_risk_flags)
                    if str(flag)
                )
            )
            risk_rank = {"none": 0, "medium": 1, "high": 2}
            merged["risk_level"] = max(
                (
                    str(existing_payload.get("risk_level", "none")),
                    str(payload.get("risk_level", "none")),
                ),
                key=lambda value: risk_rank.get(value, 0),
            )
            priority_rank = {
                "watch": 0,
                "normal": 1,
                "high": 2,
                "urgent": 3,
            }
            merged["priority"] = max(
                (
                    str(existing_payload.get("priority", "watch")),
                    str(payload.get("priority", "watch")),
                ),
                key=lambda value: priority_rank.get(value, 0),
            )
            existing_priority_reasons = (
                existing_payload.get("priority_reasons") or []
            )
            current_priority_reasons = payload.get("priority_reasons") or []
            if isinstance(existing_priority_reasons, str):
                existing_priority_reasons = [existing_priority_reasons]
            if isinstance(current_priority_reasons, str):
                current_priority_reasons = [current_priority_reasons]
            merged["priority_reasons"] = list(
                dict.fromkeys(
                    str(reason)
                    for reason in (
                        *existing_priority_reasons,
                        *current_priority_reasons,
                    )
                    if str(reason)
                )
            )
            merged["future_launch_signal"] = bool(
                merged.get("future_launch_signal")
            )
            merged["expired"] = bool(merged.get("expired"))

            merged_addresses: dict[str, str] = {}
            for address in (*existing_addresses, *incoming_addresses):
                merged_addresses.setdefault(address.lower(), address)
            for source in source_rows:
                for address in addresses(source):
                    merged_addresses.setdefault(address.lower(), address)
            all_addresses = list(merged_addresses.values())
            merged["contract_addresses"] = all_addresses
            merged["contract_address"] = (
                all_addresses[0] if len(all_addresses) == 1 else ""
            )
            merged["token_address"] = merged["contract_address"]
            merged["contract_address_ambiguous"] = len(all_addresses) > 1
            if len(all_addresses) > 1:
                if "ambiguous_contract_addresses" not in merged["risk_flags"]:
                    merged["risk_flags"].append(
                        "ambiguous_contract_addresses"
                    )
                if merged["risk_level"] == "none":
                    merged["risk_level"] = "medium"

            primary_source = max(
                (
                    source
                    for source in source_rows
                ),
                key=lambda source: (
                    source_rank.get(
                        str(source.get("source_kind", "")).lower(),
                        0,
                    ),
                    source_event_at(source),
                ),
                default=None,
            )
            if primary_source:
                primary_kind = str(
                    primary_source.get("source_kind", "discovery")
                ).lower()
                merged["source_kind"] = primary_kind
                merged["source_account"] = str(
                    primary_source.get("handle")
                    or primary_source.get("author")
                    or ""
                )
                merged["source_post_id"] = str(
                    primary_source.get("post_id") or ""
                )
                merged["source_url"] = str(
                    primary_source.get("post_url")
                    or primary_source.get("url")
                    or ""
                )
                merged["source_provider"] = str(
                    primary_source.get("provider") or ""
                )
                merged["source_posted_at"] = source_event_at(primary_source)
                merged["created_at"] = merged["source_posted_at"]
            priority_event_source = max(
                source_rows,
                key=lambda source: (
                    priority_rank.get(
                        str(source.get("priority", "watch")).lower(),
                        0,
                    ),
                    source_event_at(source),
                ),
                default=None,
            )
            merged["event_at"] = (
                source_event_at(priority_event_source)
                if priority_event_source
                else payload_event_at(merged)
            )

            official_source = next(
                (
                    source
                    for source in source_rows
                    if str(source.get("source_kind", "")).lower()
                    == "official"
                ),
                None,
            )
            if official_source:
                merged["official_x"] = {
                    "handle": str(
                        official_source.get("handle")
                        or official_source.get("author")
                        or ""
                    ),
                    "post_url": str(
                        official_source.get("post_url")
                        or official_source.get("url")
                        or ""
                    ),
                    "posted_at_ms": int(
                        official_source.get("source_posted_at")
                        or official_source.get("created_at")
                        or 0
                    )
                    * 1_000,
                    "summary": str(
                        official_source.get("summary", "")
                    ),
                    "account_mapping_confirmed": True,
                }
            merged["important_x"] = [
                source
                for source in source_rows
                if str(source.get("source_kind", "")).lower()
                == "important"
            ]
            merged["third_party_evidence"] = [
                source
                for source in source_rows
                if str(source.get("source_kind", "")).lower()
                == "third_party"
            ]
            trusted_ca_source = any(
                str(source.get("source_kind", "")).lower()
                in {"official", "important"}
                and addresses(source)
                for source in source_rows
            )
            if not trusted_ca_source:
                trusted_ca_source = bool(
                    (
                        incoming_kind in {"official", "important"}
                        and incoming_addresses
                    )
                    or (
                        str(
                            existing_payload.get("source_kind", "")
                        ).lower()
                        in {"official", "important"}
                        and existing_addresses
                    )
                )
            official_future_source = any(
                str(source.get("source_kind", "")).lower() == "official"
                and bool(source.get("future_launch_signal"))
                and not bool(source.get("expired"))
                for source in source_rows
            )
            if not official_future_source:
                official_future_source = bool(
                    str(merged.get("source_kind", "")).lower() == "official"
                    and merged.get("future_launch_signal")
                    and not merged.get("expired")
                )
            merged["notification_eligible"] = bool(
                trusted_ca_source or official_future_source
            )
            merged["updated_at"] = int(merged["last_seen_at"])
            connection.execute(
                """
                INSERT INTO launch_radar_projects (
                    project_id, status, score, first_seen_at, last_seen_at,
                    prepared_at, ignored_at, notified_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    status = excluded.status,
                    score = 0,
                    first_seen_at = MIN(
                        first_seen_at, excluded.first_seen_at
                    ),
                    last_seen_at = MAX(
                        last_seen_at, excluded.last_seen_at
                    ),
                    prepared_at = excluded.prepared_at,
                    ignored_at = excluded.ignored_at,
                    notified_at = excluded.notified_at,
                    payload_json = excluded.payload_json
                """,
                (
                    project_id,
                    status,
                    0,
                    int(merged["first_seen_at"]),
                    int(merged["last_seen_at"]),
                    prepared_at,
                    ignored_at,
                    notified_at,
                    json.dumps(
                        merged,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                ),
            )
            changed += 1
        connection.commit()
        return changed

    def launch_projects(
        self,
        status: str | None = None,
        limit: int = 100,
        since: int = 0,
    ) -> list[dict[str, Any]]:
        normalized = str(status or "").strip().lower()
        if normalized in {"", "all"}:
            normalized = ""
        elif normalized == "review":
            normalized = "new"
        elif normalized not in {"new", "prepared", "ignored"}:
            raise ValueError("invalid launch radar state")
        limit = min(500, max(1, int(limit)))
        if normalized:
            rows = self._connection().execute(
                "SELECT * FROM launch_radar_projects "
                "WHERE status = ? AND last_seen_at >= ? "
                "ORDER BY CASE LOWER(COALESCE("
                "json_extract(CASE WHEN json_valid(payload_json) "
                "THEN payload_json ELSE '{}' END, '$.priority'), 'watch')) "
                "WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 "
                "WHEN 'normal' THEN 2 ELSE 3 END, "
                "COALESCE(json_extract(CASE WHEN json_valid(payload_json) "
                "THEN payload_json ELSE '{}' END, '$.event_at'), "
                "last_seen_at) DESC, last_seen_at DESC LIMIT ?",
                (normalized, int(since), limit),
            ).fetchall()
        else:
            rows = self._connection().execute(
                "SELECT * FROM launch_radar_projects "
                "WHERE last_seen_at >= ? "
                "ORDER BY CASE status "
                "WHEN 'new' THEN 0 WHEN 'prepared' THEN 1 ELSE 2 END, "
                "CASE LOWER(COALESCE("
                "json_extract(CASE WHEN json_valid(payload_json) "
                "THEN payload_json ELSE '{}' END, '$.priority'), 'watch')) "
                "WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 "
                "WHEN 'normal' THEN 2 ELSE 3 END, "
                "COALESCE(json_extract(CASE WHEN json_valid(payload_json) "
                "THEN payload_json ELSE '{}' END, '$.event_at'), "
                "last_seen_at) DESC, last_seen_at DESC LIMIT ?",
                (int(since), limit),
            ).fetchall()
        return [self._launch_radar_project_from_row(row) for row in rows]

    def launch_project(self, project_id: str) -> dict[str, Any] | None:
        row = self._connection().execute(
            "SELECT * FROM launch_radar_projects WHERE project_id = ?",
            (str(project_id).strip(),),
        ).fetchone()
        return self._launch_radar_project_from_row(row) if row else None

    def pending_launch_project_notifications(
        self,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        rows = self._connection().execute(
            "SELECT * FROM launch_radar_projects "
            "WHERE status IN ('new', 'prepared') AND notified_at = 0 "
            "AND LOWER(COALESCE("
            "json_extract(CASE WHEN json_valid(payload_json) "
            "THEN payload_json ELSE '{}' END, '$.source_kind'), '')) "
            "IN ('official', 'important') "
            "AND COALESCE(json_extract(CASE WHEN json_valid(payload_json) "
            "THEN payload_json ELSE '{}' END, "
            "'$.notification_eligible'), 0) = 1 "
            "ORDER BY CASE LOWER(COALESCE("
            "json_extract(payload_json, '$.priority'), 'watch')) "
            "WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 "
            "WHEN 'normal' THEN 2 ELSE 3 END, "
            "COALESCE(json_extract(payload_json, '$.event_at'), "
            "first_seen_at) DESC, first_seen_at ASC LIMIT ?",
            (min(500, max(1, int(limit))),),
        ).fetchall()
        return [self._launch_radar_project_from_row(row) for row in rows]

    def mark_launch_project_notified(
        self,
        project_id: str,
        *,
        notified_at: int | None = None,
    ) -> bool:
        timestamp = int(notified_at or time.time())
        connection = self._connection()
        cursor = connection.execute(
            "UPDATE launch_radar_projects SET notified_at = ? "
            "WHERE project_id = ? AND notified_at = 0",
            (
                timestamp,
                str(project_id).strip(),
            ),
        )
        connection.commit()
        return int(cursor.rowcount) == 1

    def set_launch_project_status(
        self,
        project_id: str,
        status: str,
        now: int | None = None,
    ) -> dict[str, Any] | None:
        normalized = str(status or "").strip().lower()
        if normalized not in {"new", "prepared", "ignored"}:
            raise ValueError("invalid launch radar status")
        timestamp = int(now or time.time())
        connection = self._connection()
        row = connection.execute(
            "SELECT * FROM launch_radar_projects WHERE project_id = ?",
            (str(project_id).strip(),),
        ).fetchone()
        if not row:
            return None
        prepared_at = timestamp if normalized == "prepared" else 0
        ignored_at = timestamp if normalized == "ignored" else 0
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except json.JSONDecodeError:
            payload = {}
        payload["status"] = normalized
        payload["state"] = normalized
        payload["prepared_at"] = prepared_at
        payload["ignored_at"] = ignored_at
        connection.execute(
            "UPDATE launch_radar_projects SET status = ?, prepared_at = ?, "
            "ignored_at = ?, payload_json = ? WHERE project_id = ?",
            (
                normalized,
                prepared_at,
                ignored_at,
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                str(project_id).strip(),
            ),
        )
        connection.commit()
        return self.launch_project(project_id)

    def launch_project_counts(self) -> dict[str, int]:
        result = {"all": 0, "new": 0, "prepared": 0, "ignored": 0}
        rows = self._connection().execute(
            "SELECT status, COUNT(*) AS total "
            "FROM launch_radar_projects GROUP BY status"
        )
        for row in rows:
            status = str(row["status"])
            total = int(row["total"])
            result[status] = total
            result["all"] += total
        return result

    def prune_launch_projects(self, before: int) -> int:
        connection = self._connection()
        cursor = connection.execute(
            "DELETE FROM launch_radar_projects "
            "WHERE last_seen_at < ? AND status != 'prepared'",
            (int(before),),
        )
        connection.commit()
        return max(0, int(cursor.rowcount))

    def update_candidate_media(
        self,
        candidate_id: str,
        *,
        source_media_url: str,
        image_url: str,
        media_status: str,
        media_error: str = "",
    ) -> dict[str, Any] | None:
        connection = self._connection()
        row = connection.execute(
            "SELECT payload_json FROM candidates WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()
        if not row:
            return None
        payload = json.loads(str(row["payload_json"]))
        payload["source_media_url"] = str(source_media_url or "")
        payload["selected_image_url"] = str(image_url or "")
        payload["selected_media_url"] = str(image_url or "")
        payload["selected_media_type"] = "photo" if image_url else ""
        payload["media_status"] = str(media_status or "")
        payload["media_error"] = str(media_error or "")[:200]
        posts = payload.get("source_posts")
        if isinstance(posts, list) and posts and isinstance(posts[0], dict):
            posts[0]["media_urls"] = [image_url] if image_url else []
            posts[0]["media_assets"] = (
                [{"media_type": "photo", "preview_url": image_url}]
                if image_url
                else []
            )
        connection.execute(
            "UPDATE candidates SET payload_json = ? WHERE candidate_id = ?",
            (
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                candidate_id,
            ),
        )
        connection.commit()
        return payload

    @staticmethod
    def _material_key(candidate: dict[str, Any]) -> tuple[str, str, str, str]:
        def normalized(value: Any) -> str:
            return "".join(
                character.lower()
                for character in str(value or "")
                if character.isalnum()
            )

        media_url = str(
            candidate.get("selected_image_url")
            or candidate.get("selected_media_url")
            or ""
        ).strip()
        parsed = urlsplit(media_url)
        media_identity = media_url.lower()
        if (parsed.hostname or "").lower() in {
            "pbs.twimg.com",
            "video.twimg.com",
        }:
            media_identity = f"{parsed.hostname}{parsed.path}".lower()

        return (
            normalized(candidate.get("suggested_name")),
            normalized(candidate.get("suggested_symbol")),
            media_identity,
            str(candidate.get("source_metadata_cid") or "").strip().lower(),
        )

    def recent_material_candidate(
        self,
        candidate: dict[str, Any],
        *,
        since: int,
    ) -> dict[str, Any] | None:
        """Find an already scheduled release of the same short-lived material."""
        target = self._material_key(candidate)
        target_fingerprint = str(candidate.get("media_fingerprint") or "")
        rows = self._connection().execute(
            "SELECT candidate_id, state, payload_json FROM candidates "
            "WHERE candidate_id != ? AND last_seen_at >= ? "
            "AND state IN ('approved', 'queued', 'published') "
            "ORDER BY last_seen_at DESC LIMIT 200",
            (str(candidate.get("candidate_id", "")), since),
        )
        for row in rows:
            payload = json.loads(str(row["payload_json"]))
            same_fingerprint = fingerprints_similar(
                target_fingerprint,
                str(payload.get("media_fingerprint") or ""),
            )
            if not same_fingerprint and self._material_key(payload) != target:
                continue
            payload["candidate_id"] = str(row["candidate_id"])
            payload["state"] = str(row["state"])
            return payload
        return None

    def media_spread_authors(
        self,
        *,
        candidate_id: str,
        media_fingerprint: str,
        since: int,
    ) -> tuple[str, ...]:
        """Return distinct X authors that posted the same visual material."""
        if not media_fingerprint:
            return ()
        rows = self._connection().execute(
            "SELECT candidate_id, payload_json FROM candidates "
            "WHERE last_seen_at >= ? ORDER BY last_seen_at DESC LIMIT 600",
            (since,),
        )
        authors: set[str] = set()
        for row in rows:
            payload = json.loads(str(row["payload_json"]))
            fingerprint = str(payload.get("media_fingerprint") or "")
            if str(row["candidate_id"]) != candidate_id and not fingerprints_similar(
                media_fingerprint,
                fingerprint,
            ):
                continue
            authors.update(
                str(author).lower()
                for author in payload.get("spread_authors", [])
                if str(author)
            )
            authors.update(
                str(post.get("author", "")).lower()
                for post in payload.get("source_posts", [])
                if str(post.get("author", ""))
            )
        return tuple(sorted(authors))

    def has_bankr_reply_ca_launch(self, canonical_post_id: str) -> bool:
        prefix = "bankr-ca:"
        if not canonical_post_id.lower().startswith(prefix):
            return False
        address = canonical_post_id[len(prefix) :].strip().lower()
        if not address or not address.isalnum():
            return False
        row = self._connection().execute(
            "SELECT 1 FROM launch_jobs WHERE status IN "
            "('queued', 'preparing', 'prepared', 'broadcasting', 'confirmed') "
            "AND ("
            "LOWER(COALESCE(json_extract(proposal_json, '$.canonical_post_id'), '')) = ? "
            "OR ("
            "LOWER(COALESCE(json_extract(proposal_json, '$.source_posts[0].author'), '')) = 'bankrbot' "
            "AND LOWER(COALESCE(json_extract(proposal_json, '$.source_posts[0].event_type'), '')) = 'reply' "
            "AND INSTR(LOWER(proposal_json), ?) > 0"
            ")"
            ") LIMIT 1",
            (canonical_post_id.lower(), address),
        ).fetchone()
        return row is not None

    @staticmethod
    def _proposal(
        candidate: dict[str, Any],
        now: int,
        *,
        wallet_slot: str = "",
        wallet_address: str = "",
        publisher_mode: str = "dry_run",
        launch_platform: str = "flap",
    ) -> dict[str, Any]:
        normalized_platform = str(launch_platform or "flap").strip().lower()
        if normalized_platform not in {"flap", "noxa"}:
            raise ValueError("launch platform must be flap or noxa")
        source_posts = candidate["source_posts"]
        inherit_source_images = (
            str(candidate.get("image_strategy", ""))
            != "bankr_reply_text_card"
        )
        image_candidates = (
            tuple(
                dict.fromkeys(
                    str(url)
                    for post in source_posts
                    for field in ("referenced_media_urls", "media_urls")
                    for url in post.get(field, [])
                    if str(url)
                )
            )
            if inherit_source_images
            else ()
        )
        source_urls = tuple(
            dict.fromkeys(
                str(url)
                for post in source_posts
                for url in (post.get("url", ""), post.get("referenced_url", ""))
                if str(url)
            )
        )
        primary = source_posts[0] if source_posts else {}
        return {
            "candidate_id": candidate["candidate_id"],
            "canonical_post_id": candidate.get("canonical_post_id", ""),
            "name": candidate["suggested_name"],
            "symbol": candidate["suggested_symbol"],
            "category": candidate.get("category", "general"),
            "description": str(
                candidate.get("description")
                or primary.get("referenced_text")
                or primary.get("text")
                or ""
            ),
            "selected_image_url": candidate.get("selected_image_url", ""),
            "selected_media_url": candidate.get("selected_media_url", ""),
            "selected_media_type": candidate.get("selected_media_type", ""),
            "source_media_url": candidate.get("source_media_url", ""),
            "media_status": candidate.get("media_status", ""),
            "media_error": candidate.get("media_error", ""),
            "image_strategy": candidate.get("image_strategy", ""),
            "source_metadata_cid": candidate.get("source_metadata_cid", ""),
            "source_token_address": candidate.get("source_token_address", ""),
            "source_tx_hash": candidate.get("source_tx_hash", ""),
            "media_fingerprint": candidate.get("media_fingerprint", ""),
            "visual_text": candidate.get("visual_text", ""),
            "visual_subject": candidate.get("visual_subject", ""),
            "discovery_bucket": candidate.get("discovery_bucket", ""),
            "image_candidates": list(image_candidates),
            "source_urls": list(source_urls),
            "source_posts": [
                {
                    "post_id": post["post_id"],
                    "author": post["author"],
                    "text": post.get("text", ""),
                    "created_at": int(post.get("created_at", 0) or 0),
                    "fetched_at": int(post.get("fetched_at", 0) or 0),
                    "likes": int(post.get("likes", 0) or 0),
                    "reposts": int(post.get("reposts", 0) or 0),
                    "replies": int(post.get("replies", 0) or 0),
                    "quotes": int(post.get("quotes", 0) or 0),
                    "views": int(post.get("views", 0) or 0),
                    "event_type": post.get("event_type", "post"),
                    "conversation_id": post.get("conversation_id", ""),
                    "source_kind": post.get("source_kind", "x"),
                    "source_channel": post.get("source_channel", "discovery"),
                    "matched_rule_tags": list(
                        post.get("matched_rule_tags", [])
                    ),
                    "url": post["url"],
                    "media_urls": list(post.get("media_urls", [])),
                    "media_assets": list(post.get("media_assets", [])),
                    "referenced_post_id": post.get("referenced_post_id", ""),
                    "referenced_author": post.get("referenced_author", ""),
                    "referenced_text": post.get("referenced_text", ""),
                    "referenced_url": post.get("referenced_url", ""),
                    "referenced_media_urls": list(
                        post.get("referenced_media_urls", [])
                    ),
                    "referenced_media_assets": list(
                        post.get("referenced_media_assets", [])
                    ),
                    "referenced_created_at": int(
                        post.get("referenced_created_at", 0) or 0
                    ),
                    "referenced_likes": int(
                        post.get("referenced_likes", 0) or 0
                    ),
                    "referenced_reposts": int(
                        post.get("referenced_reposts", 0) or 0
                    ),
                    "referenced_replies": int(
                        post.get("referenced_replies", 0) or 0
                    ),
                    "referenced_quotes": int(
                        post.get("referenced_quotes", 0) or 0
                    ),
                    "referenced_views": int(
                        post.get("referenced_views", 0) or 0
                    ),
                    "token_address": post.get("token_address", ""),
                    "creator_address": post.get("creator_address", ""),
                    "tx_hash": post.get("tx_hash", ""),
                }
                for post in source_posts
            ],
            "created_at": now,
            "wallet_slot": wallet_slot,
            "wallet_address": wallet_address,
            "publisher": publisher_mode,
            "launch_platform": normalized_platform,
        }

    def approve(self, candidate_id: str, now: int) -> dict[str, Any]:
        connection = self._connection()
        candidate = self.candidate(candidate_id)
        if candidate is None:
            raise KeyError(candidate_id)
        if candidate["state"] != "ready":
            raise ValueError(f"candidate state is {candidate['state']}")
        proposal = self._proposal(candidate, now)
        with connection:
            connection.execute(
                "UPDATE candidates SET state = 'approved', action_at = ? "
                "WHERE candidate_id = ?",
                (now, candidate_id),
            )
            connection.execute(
                "INSERT OR REPLACE INTO launch_outbox "
                "(candidate_id, created_at, status, proposal_json) "
                "VALUES (?, ?, 'awaiting_publisher', ?)",
                (
                    candidate_id,
                    now,
                    json.dumps(proposal, ensure_ascii=False, separators=(",", ":")),
                ),
            )
        return proposal

    def enqueue(
        self,
        candidate_id: str,
        now: int,
        *,
        wallet_slot: str,
        wallet_address: str,
        publisher_mode: str,
        launch_platform: str = "flap",
    ) -> dict[str, Any]:
        connection = self._connection()
        candidate = self.candidate(candidate_id)
        if candidate is None:
            raise KeyError(candidate_id)
        if candidate["state"] != "ready":
            raise ValueError(f"candidate state is {candidate['state']}")
        proposal = self._proposal(
            candidate,
            now,
            wallet_slot=wallet_slot,
            wallet_address=wallet_address,
            publisher_mode=publisher_mode,
            launch_platform=launch_platform,
        )
        status = "dry_run" if publisher_mode == "dry_run" else "queued"
        with connection:
            connection.execute(
                "UPDATE candidates SET state = 'queued', action_at = ? "
                "WHERE candidate_id = ? AND state = 'ready'",
                (now, candidate_id),
            )
            connection.execute(
                "INSERT OR IGNORE INTO launch_outbox "
                "(candidate_id, created_at, status, proposal_json) "
                "VALUES (?, ?, ?, ?)",
                (
                    candidate_id,
                    now,
                    status,
                    json.dumps(proposal, ensure_ascii=False, separators=(",", ":")),
                ),
            )
        proposal["status"] = status
        return proposal

    def enqueue_variants(
        self,
        candidate_id: str,
        now: int,
        *,
        assignments: Iterable[tuple[str, str]],
        publisher_mode: str,
        launch_platform: str = "flap",
    ) -> list[dict[str, Any]]:
        connection = self._connection()
        candidate = self.candidate(candidate_id)
        if candidate is None:
            raise KeyError(candidate_id)
        if candidate["state"] != "ready":
            raise ValueError(f"candidate state is {candidate['state']}")
        plans = list(candidate.get("variant_plan") or [])
        if not plans:
            plans = [
                {
                    "index": 1,
                    "name": candidate["suggested_name"],
                    "symbol": candidate["suggested_symbol"],
                    "treatment": "literal_fast_path",
                    "image_strategy": candidate.get("image_strategy", ""),
                    "delay_seconds": 0,
                }
            ]
        pairs = list(assignments)
        if not pairs:
            raise ValueError("no wallet assignment")
        wallet_positions = [
            int(plan.get("wallet_position", plan.get("index", 1)))
            for plan in plans
        ]
        if min(wallet_positions) < 1 or max(wallet_positions) > len(pairs):
            raise ValueError("wallet assignments do not cover the variant plan")
        if len(set(wallet_positions)) != len(wallet_positions):
            raise ValueError("one source meme cannot reuse a wallet position")
        assigned_addresses = [
            str(pairs[position - 1][1]).lower() for position in wallet_positions
        ]
        if len(set(assigned_addresses)) != len(assigned_addresses):
            raise ValueError("one source meme cannot reuse a wallet address")
        canonical_post_id = str(candidate.get("canonical_post_id") or candidate_id)
        existing_rows = connection.execute(
            "SELECT proposal_json FROM launch_jobs "
            "WHERE COALESCE(NULLIF(json_extract(proposal_json, '$.canonical_post_id'), ''), "
            "candidate_id) = ? AND status != 'cancelled'",
            (canonical_post_id,),
        )
        previously_assigned = {
            str(json.loads(str(row["proposal_json"])).get("wallet_address", "")).lower()
            for row in existing_rows
        }
        reused_addresses = sorted(set(assigned_addresses) & previously_assigned)
        if reused_addresses:
            raise ValueError(
                "one source meme cannot reuse a wallet address from an earlier job"
            )
        status = "dry_run" if publisher_mode == "dry_run" else "queued"
        proposals: list[dict[str, Any]] = []
        with connection:
            for plan, wallet_position in zip(plans, wallet_positions):
                wallet_slot, wallet_address = pairs[wallet_position - 1]
                variant_index = int(plan.get("index", len(proposals) + 1))
                variant_id = f"{candidate_id}:{variant_index}"
                proposal = self._proposal(
                    candidate,
                    now,
                    wallet_slot=wallet_slot,
                    wallet_address=wallet_address,
                    publisher_mode=publisher_mode,
                    launch_platform=launch_platform,
                )
                proposal.update(
                    {
                        "variant_id": variant_id,
                        "variant_index": variant_index,
                        "variant_count": len(plans),
                        "wave": int(plan.get("wave", 1)),
                        "wallet_position": wallet_position,
                        "name": str(plan.get("name") or proposal["name"]),
                        "symbol": str(plan.get("symbol") or proposal["symbol"]),
                        "treatment": str(plan.get("treatment", "")),
                        "image_strategy": str(
                            plan.get("image_strategy")
                            or proposal["image_strategy"]
                        ),
                        "delay_seconds": int(plan.get("delay_seconds", 0)),
                        "heat_gate": str(plan.get("heat_gate", "")),
                        "scheduled_at": now
                        + int(plan.get("delay_seconds", 0)),
                    }
                )
                connection.execute(
                    "INSERT OR IGNORE INTO launch_jobs "
                    "(variant_id, candidate_id, variant_index, created_at, scheduled_at, "
                    "updated_at, status, proposal_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        variant_id,
                        candidate_id,
                        variant_index,
                        now,
                        int(proposal["scheduled_at"]),
                        now,
                        status,
                        json.dumps(
                            proposal,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                    ),
                )
                proposal["status"] = status
                proposals.append(proposal)
            connection.execute(
                "UPDATE candidates SET state = 'queued', action_at = ? "
                "WHERE candidate_id = ? AND state = 'ready'",
                (now, candidate_id),
            )
        return proposals

    def recover_stale_launch_jobs(self, before: int) -> int:
        connection = self._connection()
        changed = connection.execute(
            "UPDATE launch_jobs SET status = 'queued', updated_at = ?, "
            "error = 'recovered after interrupted preparation' "
            "WHERE status IN ('preparing', 'prepared') AND updated_at < ?",
            (int(time.time()), before),
        ).rowcount
        connection.commit()
        return changed

    def claim_due_launch_job(self, now: int) -> dict[str, Any] | None:
        connection = self._connection()
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                "SELECT id, attempt_count, proposal_json FROM launch_jobs "
                "WHERE status = 'queued' AND scheduled_at <= ? "
                "ORDER BY CASE "
                "WHEN variant_index = 1 THEN 0 "
                "WHEN COALESCE(json_extract(proposal_json, '$.heat_gate'), '') = '' THEN 1 "
                "ELSE 2 END, scheduled_at ASC, id ASC LIMIT 1",
                (now,),
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            changed = connection.execute(
                "UPDATE launch_jobs SET status = 'preparing', updated_at = ?, "
                "attempt_count = attempt_count + 1, error = '' "
                "WHERE id = ? AND status = 'queued'",
                (now, row["id"]),
            ).rowcount
            if not changed:
                connection.rollback()
                return None
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        proposal = json.loads(row["proposal_json"])
        proposal["job_id"] = int(row["id"])
        proposal["attempt_count"] = int(row["attempt_count"]) + 1
        proposal["status"] = "preparing"
        return proposal

    def launch_job_with_status(self, status: str) -> dict[str, Any] | None:
        row = self._connection().execute(
            "SELECT id, attempt_count, updated_at, tx_hash, token_address, error, proposal_json "
            "FROM launch_jobs WHERE status = ? ORDER BY updated_at ASC, id ASC LIMIT 1",
            (status,),
        ).fetchone()
        if row is None:
            return None
        proposal = json.loads(row["proposal_json"])
        proposal.update(
            {
                "job_id": int(row["id"]),
                "attempt_count": int(row["attempt_count"]),
                "updated_at": int(row["updated_at"]),
                "status": status,
                "tx_hash": str(row["tx_hash"] or proposal.get("tx_hash", "")),
                "token_address": str(
                    row["token_address"] or proposal.get("token_address", "")
                ),
                "error": str(row["error"] or ""),
            }
        )
        return proposal

    def update_launch_job(
        self,
        job_id: int,
        *,
        status: str,
        proposal: dict[str, Any],
        now: int,
        error: str = "",
    ) -> None:
        payload = {
            key: value
            for key, value in proposal.items()
            if key not in {"job_id", "attempt_count", "status", "error"}
        }
        self._connection().execute(
            "UPDATE launch_jobs SET status = ?, updated_at = ?, proposal_json = ?, "
            "tx_hash = ?, token_address = ?, error = ? WHERE id = ?",
            (
                status,
                now,
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                str(payload.get("tx_hash", "")),
                str(payload.get("token_address", "")),
                error[:1000],
                job_id,
            ),
        )
        self._connection().commit()

    def used_wallet_addresses(
        self,
        canonical_post_id: str,
        *,
        exclude_job_id: int = 0,
    ) -> set[str]:
        rows = self._connection().execute(
            "SELECT id, proposal_json FROM launch_jobs "
            "WHERE COALESCE(NULLIF(json_extract(proposal_json, '$.canonical_post_id'), ''), "
            "candidate_id) = ? AND status != 'cancelled' AND id != ?",
            (canonical_post_id, int(exclude_job_id)),
        )
        addresses: set[str] = set()
        for row in rows:
            proposal = json.loads(str(row["proposal_json"]))
            address = str(proposal.get("wallet_address", "")).lower()
            if address:
                addresses.add(address)
        return addresses

    def wallet_launch_counts(self) -> dict[str, int]:
        rows = self._connection().execute(
            "SELECT LOWER(wallet_address) AS wallet_address, COUNT(*) AS launches "
            "FROM wallet_launch_ledger WHERE wallet_address != '' "
            "GROUP BY LOWER(wallet_address)"
        )
        return {
            str(row["wallet_address"]): int(row["launches"])
            for row in rows
        }

    def wallet_pending_counts(self) -> dict[str, int]:
        rows = self._connection().execute(
            "SELECT LOWER(json_extract(proposal_json, '$.wallet_address')) AS wallet_address, "
            "COUNT(*) AS jobs FROM launch_jobs "
            "WHERE status IN ('queued', 'preparing', 'prepared', 'broadcasting') "
            "AND COALESCE(json_extract(proposal_json, '$.wallet_address'), '') != '' "
            "GROUP BY LOWER(json_extract(proposal_json, '$.wallet_address'))"
        )
        return {
            str(row["wallet_address"]): int(row["jobs"])
            for row in rows
        }

    def has_nonterminal_launch_jobs(self, addresses: Iterable[str]) -> bool:
        normalized = sorted({str(value).lower() for value in addresses if str(value)})
        if not normalized:
            return False
        placeholders = ",".join("?" for _ in normalized)
        row = self._connection().execute(
            "SELECT 1 FROM launch_jobs "
            "WHERE status IN ('queued', 'preparing', 'prepared', 'broadcasting') "
            f"AND LOWER(json_extract(proposal_json, '$.wallet_address')) IN ({placeholders}) "
            "LIMIT 1",
            normalized,
        ).fetchone()
        return row is not None

    def has_inflight_launch_jobs(self, addresses: Iterable[str]) -> bool:
        normalized = sorted({str(value).lower() for value in addresses if str(value)})
        if not normalized:
            return False
        placeholders = ",".join("?" for _ in normalized)
        row = self._connection().execute(
            "SELECT 1 FROM launch_jobs "
            "WHERE status IN ('preparing', 'prepared', 'broadcasting') "
            f"AND LOWER(json_extract(proposal_json, '$.wallet_address')) IN ({placeholders}) "
            "LIMIT 1",
            normalized,
        ).fetchone()
        return row is not None

    def reassign_launch_job(
        self,
        job_id: int,
        *,
        wallet_slot: str,
        wallet_address: str,
        now: int,
        error: str,
        scheduled_at: int | None = None,
    ) -> dict[str, Any]:
        connection = self._connection()
        row = connection.execute(
            "SELECT proposal_json FROM launch_jobs WHERE id = ?",
            (int(job_id),),
        ).fetchone()
        if row is None:
            raise KeyError(job_id)
        proposal = json.loads(str(row["proposal_json"]))
        for key in (
            "metadata_cid",
            "salt",
            "salt_attempts",
            "token_address",
            "calldata",
            "portal_address",
            "quote_amount_wei",
            "tax_rate_bps",
            "prepared_at",
            "transaction",
            "tx_hash",
            "transaction_built_at",
            "broadcast_at",
            "receipt_status",
            "confirmed_at",
            "block_number",
            "gas_used",
        ):
            proposal.pop(key, None)
        proposal["wallet_slot"] = wallet_slot
        proposal["wallet_address"] = wallet_address
        connection.execute(
            "UPDATE launch_jobs SET status = 'queued', scheduled_at = ?, updated_at = ?, "
            "attempt_count = CASE WHEN attempt_count > 0 THEN attempt_count - 1 ELSE 0 END, "
            "proposal_json = ?, tx_hash = '', token_address = '', error = ? WHERE id = ?",
            (
                int(scheduled_at if scheduled_at is not None else now),
                now,
                json.dumps(proposal, ensure_ascii=False, separators=(",", ":")),
                error[:1000],
                int(job_id),
            ),
        )
        connection.commit()
        return proposal

    def previous_heat_observation(
        self,
        candidate_id: str,
        before_variant_index: int,
    ) -> dict[str, Any] | None:
        rows = self._connection().execute(
            "SELECT proposal_json FROM launch_jobs WHERE candidate_id = ? "
            "AND variant_index < ? ORDER BY variant_index DESC",
            (candidate_id, before_variant_index),
        )
        for row in rows:
            proposal = json.loads(str(row["proposal_json"]))
            observation = proposal.get("heat_observation")
            if isinstance(observation, dict):
                return observation
        return None

    def defer_launch_job(
        self,
        job: dict[str, Any],
        *,
        now: int,
        delay_seconds: int,
        error: str,
    ) -> None:
        self._connection().execute(
            "UPDATE launch_jobs SET status = 'queued', scheduled_at = ?, "
            "updated_at = ?, error = ?, attempt_count = "
            "CASE WHEN attempt_count > 0 THEN attempt_count - 1 ELSE 0 END "
            "WHERE id = ? AND status IN ('preparing', 'prepared')",
            (
                now + max(1, delay_seconds),
                now,
                error[:1000],
                int(job["job_id"]),
            ),
        )
        self._connection().commit()

    def cancel_launch_jobs_from(
        self,
        candidate_id: str,
        variant_index: int,
        *,
        now: int,
        reason: str,
    ) -> int:
        connection = self._connection()
        with connection:
            changed = connection.execute(
                "UPDATE launch_jobs SET status = 'cancelled', updated_at = ?, "
                "error = ? WHERE candidate_id = ? AND variant_index >= ? "
                "AND status IN ('queued', 'preparing', 'prepared')",
                (now, reason[:1000], candidate_id, variant_index),
            ).rowcount
            remaining = connection.execute(
                "SELECT COUNT(*) FROM launch_jobs WHERE candidate_id = ? "
                "AND status NOT IN ('confirmed', 'failed', 'dry_run', 'cancelled')",
                (candidate_id,),
            ).fetchone()[0]
            if not remaining:
                confirmed = connection.execute(
                    "SELECT COUNT(*) FROM launch_jobs WHERE candidate_id = ? "
                    "AND status = 'confirmed'",
                    (candidate_id,),
                ).fetchone()[0]
                failed = connection.execute(
                    "SELECT COUNT(*) FROM launch_jobs WHERE candidate_id = ? "
                    "AND status = 'failed'",
                    (candidate_id,),
                ).fetchone()[0]
                state = "published" if confirmed else "failed" if failed else "rejected"
                connection.execute(
                    "UPDATE candidates SET state = ?, action_at = ? "
                    "WHERE candidate_id = ?",
                    (state, now, candidate_id),
                )
        return changed

    def retry_or_fail_launch_job(
        self,
        job: dict[str, Any],
        *,
        now: int,
        error: str,
        max_attempts: int = len(LAUNCH_RETRY_DELAYS_SECONDS) + 1,
    ) -> str:
        attempts = int(job.get("attempt_count", 1))
        status = "failed" if attempts >= max_attempts else "queued"
        delay_index = min(
            max(0, attempts - 1),
            len(LAUNCH_RETRY_DELAYS_SECONDS) - 1,
        )
        scheduled_at = (
            now
            if status == "failed"
            else now + LAUNCH_RETRY_DELAYS_SECONDS[delay_index]
        )
        connection = self._connection()
        connection.execute(
            "UPDATE launch_jobs SET status = ?, scheduled_at = ?, updated_at = ?, "
            "error = ? WHERE id = ?",
            (status, scheduled_at, now, error[:1000], int(job["job_id"])),
        )
        if status == "failed":
            connection.execute(
                "UPDATE candidates SET state = 'failed', action_at = ? "
                "WHERE candidate_id = ?",
                (now, str(job["candidate_id"])),
            )
        connection.commit()
        return status

    def cancel_queued_launch_jobs(
        self,
        *,
        min_delay_seconds: int,
        now: int,
        reason: str,
    ) -> list[dict[str, Any]]:
        if min_delay_seconds < 1:
            raise ValueError("min_delay_seconds must be positive")
        connection = self._connection()
        rows = list(
            connection.execute(
                "SELECT id, candidate_id, variant_index, scheduled_at, proposal_json "
                "FROM launch_jobs WHERE status = 'queued' "
                "AND CAST(json_extract(proposal_json, '$.delay_seconds') AS INTEGER) >= ? "
                "ORDER BY scheduled_at, id",
                (min_delay_seconds,),
            )
        )
        candidate_ids = {str(row["candidate_id"]) for row in rows}
        with connection:
            for row in rows:
                connection.execute(
                    "UPDATE launch_jobs SET status = 'cancelled', updated_at = ?, "
                    "error = ? WHERE id = ? AND status = 'queued'",
                    (now, reason[:1000], int(row["id"])),
                )
            for candidate_id in candidate_ids:
                remaining = connection.execute(
                    "SELECT COUNT(*) FROM launch_jobs WHERE candidate_id = ? "
                    "AND status NOT IN ('confirmed', 'failed', 'dry_run', 'cancelled')",
                    (candidate_id,),
                ).fetchone()[0]
                if remaining:
                    continue
                confirmed = connection.execute(
                    "SELECT COUNT(*) FROM launch_jobs WHERE candidate_id = ? "
                    "AND status = 'confirmed'",
                    (candidate_id,),
                ).fetchone()[0]
                failed = connection.execute(
                    "SELECT COUNT(*) FROM launch_jobs WHERE candidate_id = ? "
                    "AND status = 'failed'",
                    (candidate_id,),
                ).fetchone()[0]
                state = "published" if confirmed else "failed" if failed else "rejected"
                connection.execute(
                    "UPDATE candidates SET state = ?, action_at = ? "
                    "WHERE candidate_id = ?",
                    (state, now, candidate_id),
                )
        changes: list[dict[str, Any]] = []
        for row in rows:
            proposal = json.loads(str(row["proposal_json"]))
            changes.append(
                {
                    "job_id": int(row["id"]),
                    "candidate_id": str(row["candidate_id"]),
                    "variant_index": int(row["variant_index"]),
                    "scheduled_at": int(row["scheduled_at"]),
                    "delay_seconds": int(proposal.get("delay_seconds", 0)),
                    "wallet_slot": str(proposal.get("wallet_slot", "")),
                    "name": str(proposal.get("name", "")),
                    "symbol": str(proposal.get("symbol", "")),
                }
            )
        return changes

    def cancel_stale_launch_jobs(
        self,
        *,
        before: int,
        now: int,
        reason: str,
    ) -> int:
        connection = self._connection()
        rows = list(
            connection.execute(
                "SELECT DISTINCT candidate_id FROM launch_jobs "
                "WHERE created_at < ? "
                "AND status IN ('queued', 'preparing', 'prepared')",
                (before,),
            )
        )
        candidate_ids = {str(row["candidate_id"]) for row in rows}
        with connection:
            changed = connection.execute(
                "UPDATE launch_jobs SET status = 'cancelled', updated_at = ?, error = ? "
                "WHERE created_at < ? "
                "AND status IN ('queued', 'preparing', 'prepared')",
                (now, reason[:1000], before),
            ).rowcount
            for candidate_id in candidate_ids:
                remaining = connection.execute(
                    "SELECT COUNT(*) FROM launch_jobs WHERE candidate_id = ? "
                    "AND status NOT IN ('confirmed', 'failed', 'dry_run', 'cancelled')",
                    (candidate_id,),
                ).fetchone()[0]
                if remaining:
                    continue
                confirmed = connection.execute(
                    "SELECT COUNT(*) FROM launch_jobs WHERE candidate_id = ? "
                    "AND status = 'confirmed'",
                    (candidate_id,),
                ).fetchone()[0]
                failed = connection.execute(
                    "SELECT COUNT(*) FROM launch_jobs WHERE candidate_id = ? "
                    "AND status = 'failed'",
                    (candidate_id,),
                ).fetchone()[0]
                state = "published" if confirmed else "failed" if failed else "rejected"
                connection.execute(
                    "UPDATE candidates SET state = ?, action_at = ? "
                    "WHERE candidate_id = ?",
                    (state, now, candidate_id),
                )
        return int(changed)

    def pause_launch_job(
        self,
        job: dict[str, Any],
        *,
        proposal: dict[str, Any],
        now: int,
    ) -> None:
        self.update_launch_job(
            int(job["job_id"]),
            status="queued",
            proposal=proposal,
            now=now,
            error="paused by master switch before broadcast",
        )
        connection = self._connection()
        connection.execute(
            "UPDATE launch_jobs SET attempt_count = "
            "CASE WHEN attempt_count > 0 THEN attempt_count - 1 ELSE 0 END "
            "WHERE id = ?",
            (int(job["job_id"]),),
        )
        connection.commit()

    def complete_launch_job(
        self,
        job: dict[str, Any],
        *,
        proposal: dict[str, Any],
        now: int,
    ) -> bool:
        connection = self._connection()
        payload = {
            key: value
            for key, value in proposal.items()
            if key not in {"job_id", "attempt_count", "status", "error"}
        }
        inserted = False
        with connection:
            connection.execute(
                "UPDATE launch_jobs SET status = 'confirmed', updated_at = ?, "
                "proposal_json = ?, tx_hash = ?, token_address = ?, error = '' "
                "WHERE id = ?",
                (
                    now,
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    str(payload.get("tx_hash", "")),
                    str(payload.get("token_address", "")),
                    int(job["job_id"]),
                ),
            )
            address = str(payload.get("wallet_address", "")).lower()
            slot = str(payload.get("wallet_slot", ""))
            if address and slot:
                inserted = bool(
                    connection.execute(
                        "INSERT OR IGNORE INTO wallet_launch_ledger "
                        "(job_id, wallet_slot, wallet_address, confirmed_at) "
                        "VALUES (?, ?, ?, ?)",
                        (int(job["job_id"]), slot, address, now),
                    ).rowcount
                )
            remaining = connection.execute(
                "SELECT COUNT(*) FROM launch_jobs WHERE candidate_id = ? "
                "AND status NOT IN ('confirmed', 'failed', 'dry_run', 'cancelled')",
                (str(job["candidate_id"]),),
            ).fetchone()[0]
            failed = connection.execute(
                "SELECT COUNT(*) FROM launch_jobs WHERE candidate_id = ? AND status = 'failed'",
                (str(job["candidate_id"]),),
            ).fetchone()[0]
            if not remaining:
                connection.execute(
                    "UPDATE candidates SET state = ?, action_at = ? WHERE candidate_id = ?",
                    (
                        "failed" if failed else "published",
                        now,
                        str(job["candidate_id"]),
                    ),
                )
        return inserted

    def reject(self, candidate_id: str, now: int) -> None:
        connection = self._connection()
        changed = connection.execute(
            "UPDATE candidates SET state = 'rejected', action_at = ? "
            "WHERE candidate_id = ? AND state = 'ready'",
            (now, candidate_id),
        ).rowcount
        connection.commit()
        if not changed:
            raise ValueError("candidate cannot be rejected")

    def outbox(self, limit: int = 100) -> list[dict[str, Any]]:
        job_rows = list(
            self._connection().execute(
                "SELECT status, tx_hash, token_address, error, proposal_json FROM launch_jobs "
                "ORDER BY created_at DESC, variant_index ASC LIMIT ?",
                (limit,),
            )
        )
        if job_rows:
            result = []
            for row in job_rows:
                proposal = json.loads(row["proposal_json"])
                proposal["status"] = row["status"]
                proposal["tx_hash"] = row["tx_hash"] or proposal.get("tx_hash", "")
                proposal["token_address"] = row["token_address"] or proposal.get(
                    "token_address", ""
                )
                proposal["error"] = row["error"]
                result.append(proposal)
            return result
        rows = self._connection().execute(
            "SELECT status, proposal_json FROM launch_outbox "
            "ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        result = []
        for row in rows:
            proposal = json.loads(row["proposal_json"])
            proposal["status"] = row["status"]
            result.append(proposal)
        return result

    @staticmethod
    def _sniper_order_from_row(row: sqlite3.Row) -> dict[str, Any]:
        try:
            metadata_value = json.loads(str(row["metadata_json"] or "{}"))
        except json.JSONDecodeError:
            metadata_value = {}
        metadata = metadata_value if isinstance(metadata_value, dict) else {}
        order_id = int(row["id"])
        status = str(row["status"])
        amount_in = str(row["amount_in_wei"])
        min_amount_out = str(row["min_amount_out_wei"])
        expected_amount_out = str(row["expected_amount_out_wei"])
        amount_out = str(row["amount_out_wei"])
        return {
            "id": order_id,
            "order_id": order_id,
            "token_address": str(row["token_address"]),
            "source": str(row["source"]),
            "source_post_id": str(row["source_post_id"]),
            "source_author": str(row["source_author"]),
            "idempotency_key": str(row["idempotency_key"]),
            "wallet_slot": str(row["wallet_slot"]),
            "status": status,
            "state": status,
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
            # Keep the legacy database/public fields for old journals, while the
            # v2 aliases accurately describe arbitrary ERC-20 raw units.
            "amount_in_wei": amount_in,
            "min_amount_out_wei": min_amount_out,
            "expected_amount_out_wei": expected_amount_out,
            "amount_out_wei": amount_out,
            "amount_in_raw": amount_in,
            "min_amount_out_raw": min_amount_out,
            "expected_amount_out_raw": expected_amount_out,
            "amount_out_raw": amount_out,
            "pool_address": str(row["pool_address"]),
            "pool_kind": str(row["pool_kind"]),
            "router_address": str(row["router_address"]),
            "nonce": str(row["nonce"]),
            "tx_hash": str(row["tx_hash"]),
            "block_number": str(row["block_number"]),
            "error": str(row["error"]),
            "metadata": metadata,
        }

    def sniper_order(self, order_id: int) -> dict[str, Any] | None:
        row = self._connection().execute(
            "SELECT * FROM sniper_orders WHERE id = ?",
            (int(order_id),),
        ).fetchone()
        return self._sniper_order_from_row(row) if row is not None else None

    def create_sniper_order(
        self,
        *,
        token_address: str,
        source: str,
        now: int,
        source_post_id: str = "",
        source_author: str = "",
        idempotency_key: str = "",
        wallet_slot: str = "wallet-01",
        status: str = "queued",
        amount_in_wei: int | str = 0,
        min_amount_out_wei: int | str = 1,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        token = str(token_address).strip().lower()
        if not token:
            raise ValueError("token_address is required")
        source_value = str(source).strip().lower()
        if not source_value:
            raise ValueError("source is required")
        status_value = str(status).strip()
        if not status_value:
            raise ValueError("status is required")
        wallet = str(wallet_slot).strip()
        if not wallet:
            raise ValueError("wallet_slot is required")
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("metadata must be an object")

        created_at = int(now)
        post_id = str(source_post_id).strip()
        idempotency = str(idempotency_key).strip()
        connection = self._connection()
        with connection:
            cursor = connection.execute(
                "INSERT OR IGNORE INTO sniper_orders ("
                "token_address, source, source_post_id, source_author, "
                "idempotency_key, wallet_slot, status, created_at, updated_at, "
                "amount_in_wei, min_amount_out_wei, metadata_json"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    token,
                    source_value,
                    post_id,
                    str(source_author).strip(),
                    idempotency,
                    wallet,
                    status_value,
                    created_at,
                    created_at,
                    _decimal_text(
                        amount_in_wei,
                        field="amount_in_wei",
                    ),
                    _decimal_text(
                        min_amount_out_wei,
                        field="min_amount_out_wei",
                        minimum=1,
                    ),
                    json.dumps(
                        metadata or {},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                ),
            )
            order_id = int(cursor.lastrowid) if cursor.rowcount else 0
            if not order_id and idempotency:
                row = connection.execute(
                    "SELECT id FROM sniper_orders WHERE idempotency_key = ?",
                    (idempotency,),
                ).fetchone()
                order_id = int(row["id"]) if row is not None else 0
            if not order_id and post_id:
                row = connection.execute(
                    "SELECT id FROM sniper_orders WHERE source = ? "
                    "AND source_post_id = ? AND token_address = ?",
                    (source_value, post_id, token),
                ).fetchone()
                order_id = int(row["id"]) if row is not None else 0
            if not order_id:
                raise RuntimeError("sniper order insert was ignored without a match")
        result = self.sniper_order(order_id)
        if result is None:
            raise RuntimeError("created sniper order is missing")
        return result

    def update_sniper_order(
        self,
        order_id: int,
        *,
        now: int | None = None,
        status: str | None = None,
        tx_hash: str | None = None,
        pool_address: str | None = None,
        pool_kind: str | None = None,
        router_address: str | None = None,
        nonce: int | str | None = None,
        expected_amount_out_wei: int | str | None = None,
        amount_out_wei: int | str | None = None,
        block_number: int | str | None = None,
        error: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        current = self.sniper_order(order_id)
        if current is None:
            raise KeyError(order_id)
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("metadata must be an object")

        assignments = ["updated_at = ?"]
        values: list[Any] = [int(time.time()) if now is None else int(now)]

        def assign(column: str, value: Any) -> None:
            assignments.append(f"{column} = ?")
            values.append(value)

        if status is not None:
            status_value = str(status).strip()
            if not status_value:
                raise ValueError("status cannot be empty")
            assign("status", status_value)
        if tx_hash is not None:
            assign("tx_hash", str(tx_hash).strip().lower())
        if pool_address is not None:
            assign("pool_address", str(pool_address).strip().lower())
        if pool_kind is not None:
            assign("pool_kind", str(pool_kind).strip())
        if router_address is not None:
            assign("router_address", str(router_address).strip().lower())
        if nonce is not None:
            assign(
                "nonce",
                _decimal_text(
                    nonce,
                    field="nonce",
                    allow_empty=True,
                ),
            )
        if expected_amount_out_wei is not None:
            assign(
                "expected_amount_out_wei",
                _decimal_text(
                    expected_amount_out_wei,
                    field="expected_amount_out_wei",
                ),
            )
        if amount_out_wei is not None:
            assign(
                "amount_out_wei",
                _decimal_text(amount_out_wei, field="amount_out_wei"),
            )
        if block_number is not None:
            assign(
                "block_number",
                _decimal_text(
                    block_number,
                    field="block_number",
                    allow_empty=True,
                ),
            )
        if error is not None:
            assign("error", str(error)[:1000])
        if metadata is not None:
            merged_metadata = dict(current["metadata"])
            merged_metadata.update(metadata)
            assign(
                "metadata_json",
                json.dumps(
                    merged_metadata,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            )

        values.append(int(order_id))
        connection = self._connection()
        changed = connection.execute(
            f"UPDATE sniper_orders SET {', '.join(assignments)} WHERE id = ?",
            values,
        ).rowcount
        connection.commit()
        if not changed:
            raise KeyError(order_id)
        result = self.sniper_order(order_id)
        if result is None:
            raise RuntimeError("updated sniper order is missing")
        return result

    def sniper_orders(
        self,
        limit: int = 100,
        *,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        bounded_limit = min(500, max(1, int(limit)))
        if status is None:
            rows = self._connection().execute(
                "SELECT * FROM sniper_orders "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (bounded_limit,),
            )
        else:
            rows = self._connection().execute(
                "SELECT * FROM sniper_orders WHERE status = ? "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (str(status).strip(), bounded_limit),
            )
        return [self._sniper_order_from_row(row) for row in rows]

    def inflight_sniper_orders(
        self,
        wallet_slot: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        bounded_limit = min(500, max(1, int(limit)))
        statuses = ("signed", "broadcasting", "broadcast_unknown", "pending")
        placeholders = ",".join("?" for _item in statuses)
        rows = self._connection().execute(
            "SELECT * FROM sniper_orders WHERE wallet_slot = ? "
            f"AND status IN ({placeholders}) "
            "ORDER BY created_at ASC, id ASC LIMIT ?",
            (str(wallet_slot).strip(), *statuses, bounded_limit),
        )
        return [self._sniper_order_from_row(row) for row in rows]

    def has_executed_sniper_token(
        self,
        token_address: str,
        wallet_slot: str,
    ) -> bool:
        statuses = (
            "signed",
            "broadcasting",
            "broadcast_unknown",
            "pending",
            "confirmed",
            "reverted",
        )
        placeholders = ",".join("?" for _item in statuses)
        row = self._connection().execute(
            "SELECT 1 FROM sniper_orders WHERE token_address = ? "
            "AND wallet_slot = ? "
            f"AND status IN ({placeholders}) LIMIT 1",
            (
                str(token_address).strip().lower(),
                str(wallet_slot).strip(),
                *statuses,
            ),
        ).fetchone()
        return row is not None

    @staticmethod
    def _nft_mint_order_from_row(row: sqlite3.Row) -> dict[str, Any]:
        try:
            metadata_value = json.loads(str(row["metadata_json"] or "{}"))
        except json.JSONDecodeError:
            metadata_value = {}
        order_id = int(row["id"])
        return {
            "id": order_id,
            "order_id": order_id,
            "campaign_id": str(row["campaign_id"]),
            "wallet_slot": str(row["wallet_slot"]),
            "wallet_address": str(row["wallet_address"]),
            "quantity": int(row["quantity"]),
            "value_wei": str(row["value_wei"]),
            "status": str(row["status"]),
            "state": str(row["status"]),
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
            "nonce": str(row["nonce"]),
            "expected_hash": str(row["expected_hash"]),
            "tx_hash": str(row["tx_hash"]),
            "block_number": str(row["block_number"]),
            "gas_used": str(row["gas_used"]),
            "error": str(row["error"]),
            "metadata": (
                metadata_value if isinstance(metadata_value, dict) else {}
            ),
        }

    def nft_mint_order(self, order_id: int) -> dict[str, Any] | None:
        row = self._connection().execute(
            "SELECT * FROM nft_mint_orders WHERE id = ?",
            (int(order_id),),
        ).fetchone()
        return self._nft_mint_order_from_row(row) if row is not None else None

    def create_nft_mint_order(
        self,
        *,
        campaign_id: str,
        wallet_slot: str,
        wallet_address: str,
        quantity: int,
        value_wei: int | str,
        now: int,
        status: str = "queued",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        campaign = str(campaign_id).strip()
        slot = str(wallet_slot).strip()
        address = str(wallet_address).strip().lower()
        state = str(status).strip()
        count = int(quantity)
        if not campaign or not slot or not address or not state:
            raise ValueError("mint order identity fields are required")
        if count < 1:
            raise ValueError("mint quantity must be positive")
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("metadata must be an object")
        created_at = int(now)
        connection = self._connection()
        with connection:
            connection.execute(
                "INSERT OR IGNORE INTO nft_mint_orders ("
                "campaign_id, wallet_slot, wallet_address, quantity, value_wei, "
                "status, created_at, updated_at, metadata_json"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    campaign,
                    slot,
                    address,
                    count,
                    _decimal_text(value_wei, field="value_wei"),
                    state,
                    created_at,
                    created_at,
                    json.dumps(
                        metadata or {},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                ),
            )
            row = connection.execute(
                "SELECT * FROM nft_mint_orders "
                "WHERE campaign_id = ? AND wallet_slot = ?",
                (campaign, slot),
            ).fetchone()
        if row is None:
            raise RuntimeError("created NFT mint order is missing")
        return self._nft_mint_order_from_row(row)

    def update_nft_mint_order(
        self,
        order_id: int,
        *,
        now: int | None = None,
        status: str | None = None,
        nonce: int | str | None = None,
        expected_hash: str | None = None,
        tx_hash: str | None = None,
        block_number: int | str | None = None,
        gas_used: int | str | None = None,
        error: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        current = self.nft_mint_order(order_id)
        if current is None:
            raise KeyError(order_id)
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("metadata must be an object")

        assignments = ["updated_at = ?"]
        values: list[Any] = [int(time.time()) if now is None else int(now)]

        def assign_text(column: str, value: Any) -> None:
            assignments.append(f"{column} = ?")
            values.append(str(value))

        if status is not None:
            assign_text("status", str(status).strip())
        if nonce is not None:
            assign_text("nonce", _decimal_text(nonce, field="nonce"))
        if expected_hash is not None:
            assign_text("expected_hash", str(expected_hash).strip())
        if tx_hash is not None:
            assign_text("tx_hash", str(tx_hash).strip())
        if block_number is not None:
            assign_text(
                "block_number",
                _decimal_text(block_number, field="block_number"),
            )
        if gas_used is not None:
            assign_text("gas_used", _decimal_text(gas_used, field="gas_used"))
        if error is not None:
            assign_text("error", str(error))
        if metadata is not None:
            merged = dict(current.get("metadata", {}))
            merged.update(metadata)
            assign_text(
                "metadata_json",
                json.dumps(
                    merged,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            )

        values.append(int(order_id))
        connection = self._connection()
        changed = connection.execute(
            f"UPDATE nft_mint_orders SET {', '.join(assignments)} WHERE id = ?",
            values,
        ).rowcount
        connection.commit()
        if not changed:
            raise KeyError(order_id)
        result = self.nft_mint_order(order_id)
        if result is None:
            raise RuntimeError("updated NFT mint order is missing")
        return result

    def nft_mint_orders(
        self,
        limit: int = 100,
        *,
        campaign_id: str | None = None,
    ) -> list[dict[str, Any]]:
        bounded_limit = min(500, max(1, int(limit)))
        if campaign_id is None:
            rows = self._connection().execute(
                "SELECT * FROM nft_mint_orders "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (bounded_limit,),
            )
        else:
            rows = self._connection().execute(
                "SELECT * FROM nft_mint_orders WHERE campaign_id = ? "
                "ORDER BY created_at ASC, id ASC LIMIT ?",
                (str(campaign_id).strip(), bounded_limit),
            )
        return [self._nft_mint_order_from_row(row) for row in rows]

    def inflight_nft_mint_orders(
        self,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        bounded_limit = min(500, max(1, int(limit)))
        statuses = (
            "queued",
            "preparing",
            "signed",
            "broadcasting",
            "broadcast_unknown",
            "pending",
        )
        placeholders = ",".join("?" for _item in statuses)
        rows = self._connection().execute(
            "SELECT * FROM nft_mint_orders "
            f"WHERE status IN ({placeholders}) "
            "ORDER BY created_at ASC, id ASC LIMIT ?",
            (*statuses, bounded_limit),
        )
        return [self._nft_mint_order_from_row(row) for row in rows]

    def set_runtime(self, key: str, value: Any) -> None:
        connection = self._connection()
        connection.execute(
            "INSERT INTO runtime(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        connection.commit()

    def runtime(self) -> dict[str, Any]:
        return {
            row["key"]: json.loads(row["value"])
            for row in self._connection().execute("SELECT key, value FROM runtime")
        }

    def prune(self, before: int) -> None:
        connection = self._connection()
        with connection:
            stale_candidates = (
                "SELECT candidate_id FROM candidates WHERE last_seen_at < ? "
                "AND state NOT IN ('approved', 'queued', 'published')"
            )
            connection.execute(
                "DELETE FROM launch_jobs WHERE candidate_id IN ("
                + stale_candidates
                + ")",
                (before,),
            )
            connection.execute(
                "DELETE FROM launch_outbox WHERE candidate_id IN ("
                + stale_candidates
                + ")",
                (before,),
            )
            connection.execute(
                "DELETE FROM candidates WHERE last_seen_at < ? "
                "AND state NOT IN ('approved', 'queued', 'published')",
                (before,),
            )
            connection.execute("DELETE FROM posts WHERE created_at < ?", (before,))

    def close(self) -> None:
        connection = getattr(self._local, "connection", None)
        if connection is not None:
            connection.close()
            self._local.connection = None
