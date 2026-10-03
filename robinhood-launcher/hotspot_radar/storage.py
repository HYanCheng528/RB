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
from .models import Candidate, MediaAsset, SocialPost


LAUNCH_RETRY_DELAYS_SECONDS = (5, 15, 45, 120, 300)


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
                "SELECT state FROM candidates WHERE candidate_id = ?",
                (candidate.candidate_id,),
            ).fetchone()
            state = candidate.state
            if existing and existing["state"] in {
                "approved",
                "rejected",
                "queued",
                "published",
                "failed",
            }:
                connection.execute(
                    "UPDATE candidates SET last_seen_at = ? WHERE candidate_id = ?",
                    (candidate.last_seen_at, candidate.candidate_id),
                )
                continue
            payload = candidate.public_dict()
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
        rows = self._connection().execute(
            "SELECT candidate_id, state, payload_json FROM candidates "
            "WHERE candidate_id != ? AND last_seen_at >= ? "
            "AND state IN ('approved', 'queued', 'published') "
            "ORDER BY last_seen_at DESC LIMIT 200",
            (str(candidate.get("candidate_id", "")), since),
        )
        for row in rows:
            payload = json.loads(str(row["payload_json"]))
            if self._material_key(payload) != target:
                continue
            payload["candidate_id"] = str(row["candidate_id"])
            payload["state"] = str(row["state"])
            return payload
        return None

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
    ) -> dict[str, Any]:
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
            "image_strategy": candidate.get("image_strategy", ""),
            "source_metadata_cid": candidate.get("source_metadata_cid", ""),
            "source_token_address": candidate.get("source_token_address", ""),
            "source_tx_hash": candidate.get("source_tx_hash", ""),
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
                    "source_kind": post.get("source_kind", "x"),
                    "source_channel": post.get("source_channel", "discovery"),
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
                "ORDER BY scheduled_at ASC, id ASC LIMIT 1",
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
