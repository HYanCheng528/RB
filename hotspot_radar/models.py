from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any


REPOST_AUTHOR_RE = re.compile(r"^RT\s+@([A-Za-z0-9_]{1,15})\s*:", re.IGNORECASE)


@dataclass(frozen=True)
class SocialPost:
    post_id: str
    author: str
    text: str
    created_at: int
    fetched_at: int
    url: str = ""
    media_urls: tuple[str, ...] = ()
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
    mentions: tuple[str, ...] = ()
    expanded_urls: tuple[str, ...] = ()
    matched_rule_tags: tuple[str, ...] = ()
    token_address: str = ""
    creator_address: str = ""
    tx_hash: str = ""

    def public_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["media_urls"] = list(self.media_urls)
        value["hashtags"] = list(self.hashtags)
        value["referenced_media_urls"] = list(self.referenced_media_urls)
        value["mentions"] = list(self.mentions)
        value["expanded_urls"] = list(self.expanded_urls)
        value["matched_rule_tags"] = list(self.matched_rule_tags)
        match = REPOST_AUTHOR_RE.match(self.text)
        value["reposted_author"] = (
            self.referenced_author.lower()
            if self.is_repost and self.referenced_author
            else match.group(1).lower()
            if match
            else ""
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
    image_strategy: str = ""
    auto_action: str = "skip"
    skip_reason: str = ""
    canonical_post_id: str = ""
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
            "image_strategy": self.image_strategy,
            "auto_action": self.auto_action,
            "skip_reason": self.skip_reason,
            "canonical_post_id": self.canonical_post_id,
            "variant_plan": [dict(item) for item in self.variant_plan],
            "variant_policy": dict(self.variant_policy or {}),
        }
