from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any


REPOST_AUTHOR_RE = re.compile(r"^RT\s+@([A-Za-z0-9_]{1,15})\s*:", re.IGNORECASE)


@dataclass(frozen=True)
class MediaAsset:
    media_type: str
    preview_url: str
    playback_url: str = ""
    alt_text: str = ""
    width: int = 0
    height: int = 0
    duration_ms: int = 0

    @classmethod
    def from_mapping(cls, value: Any) -> MediaAsset:
        if not isinstance(value, dict):
            return cls(media_type="photo", preview_url=str(value or ""))
        return cls(
            media_type=str(value.get("media_type") or value.get("type") or "photo"),
            preview_url=str(value.get("preview_url") or value.get("url") or ""),
            playback_url=str(value.get("playback_url") or ""),
            alt_text=str(value.get("alt_text") or ""),
            width=int(value.get("width", 0) or 0),
            height=int(value.get("height", 0) or 0),
            duration_ms=int(value.get("duration_ms", 0) or 0),
        )

    def public_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SocialPost:
    post_id: str
    author: str
    text: str
    created_at: int
    fetched_at: int
    url: str = ""
    media_urls: tuple[str, ...] = ()
    media_assets: tuple[MediaAsset, ...] = ()
    hashtags: tuple[str, ...] = ()
    likes: int = 0
    reposts: int = 0
    replies: int = 0
    quotes: int = 0
    views: int = 0
    is_reply: bool = False
    is_repost: bool = False
    engagement_burst: bool = False
    source_kind: str = "x"
    source_channel: str = "discovery"
    event_type: str = "post"
    conversation_id: str = ""
    referenced_post_id: str = ""
    referenced_author: str = ""
    referenced_text: str = ""
    referenced_url: str = ""
    referenced_media_urls: tuple[str, ...] = ()
    referenced_media_assets: tuple[MediaAsset, ...] = ()
    referenced_created_at: int = 0
    referenced_likes: int = 0
    referenced_reposts: int = 0
    referenced_replies: int = 0
    referenced_quotes: int = 0
    referenced_views: int = 0
    mentions: tuple[str, ...] = ()
    expanded_urls: tuple[str, ...] = ()
    matched_rule_tags: tuple[str, ...] = ()
    author_id: str = ""
    token_address: str = ""
    creator_address: str = ""
    tx_hash: str = ""

    def public_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["media_urls"] = list(self.media_urls)
        value["media_assets"] = [item.public_dict() for item in self.media_assets]
        value["hashtags"] = list(self.hashtags)
        value["referenced_media_urls"] = list(self.referenced_media_urls)
        value["referenced_media_assets"] = [
            item.public_dict() for item in self.referenced_media_assets
        ]
        value["mentions"] = list(self.mentions)
        value["expanded_urls"] = list(self.expanded_urls)
        value["matched_rule_tags"] = list(self.matched_rule_tags)
        match = REPOST_AUTHOR_RE.match(self.text)
        value["reposted_author"] = (
            self.referenced_author.lower()
            if self.is_repost and self.referenced_author
            else match.group(1).lower() if match else ""
        )
        return value


@dataclass(frozen=True)
class Trend:
    name: str
    country: str = ""
    volume: int | None = None
    url: str = ""


@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    title: str
    terms: tuple[str, ...]
    state: str
    reasons: tuple[str, ...]
    source_posts: tuple[SocialPost, ...]
    first_seen_at: int
    last_seen_at: int
    suggested_name: str
    suggested_symbol: str
    category: str = "general"
    description: str = ""
    selected_image_url: str = ""
    selected_media_url: str = ""
    selected_media_type: str = ""
    source_media_url: str = ""
    media_status: str = ""
    media_error: str = ""
    image_strategy: str = ""
    auto_action: str = "skip"
    skip_reason: str = ""
    canonical_post_id: str = ""
    source_metadata_cid: str = ""
    source_token_address: str = ""
    source_tx_hash: str = ""
    media_fingerprint: str = ""
    visual_text: str = ""
    visual_subject: str = ""
    discovery_bucket: str = ""
    variant_plan: tuple[dict[str, Any], ...] = ()
    variant_policy: dict[str, Any] | None = None

    def public_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "title": self.title,
            "terms": list(self.terms),
            "state": self.state,
            "reasons": list(self.reasons),
            "source_posts": [post.public_dict() for post in self.source_posts],
            "first_seen_at": self.first_seen_at,
            "last_seen_at": self.last_seen_at,
            "suggested_name": self.suggested_name,
            "suggested_symbol": self.suggested_symbol,
            "category": self.category,
            "description": self.description,
            "selected_image_url": self.selected_image_url,
            "selected_media_url": self.selected_media_url,
            "selected_media_type": self.selected_media_type,
            "source_media_url": self.source_media_url,
            "media_status": self.media_status,
            "media_error": self.media_error,
            "image_strategy": self.image_strategy,
            "auto_action": self.auto_action,
            "skip_reason": self.skip_reason,
            "canonical_post_id": self.canonical_post_id,
            "source_metadata_cid": self.source_metadata_cid,
            "source_token_address": self.source_token_address,
            "source_tx_hash": self.source_tx_hash,
            "media_fingerprint": self.media_fingerprint,
            "visual_text": self.visual_text,
            "visual_subject": self.visual_subject,
            "discovery_bucket": self.discovery_bucket,
            "variant_plan": [dict(item) for item in self.variant_plan],
            "variant_policy": dict(self.variant_policy or {}),
        }
