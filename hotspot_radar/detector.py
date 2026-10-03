from __future__ import annotations

import hashlib
import re
from collections import Counter
from typing import Iterable

from .config import DetectionRules
from .material import MaterialProcessor
from .models import Candidate, SocialPost, Trend
from .variants import VariantPolicy


URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
MENTION_RE = re.compile(r"(?<!\w)@\w+")
TERM_RE = re.compile(
    r"#[A-Za-z0-9_]+|[A-Za-z][A-Za-z0-9_'-]{2,}|[\u4e00-\u9fff]{2,}"
)
SPACE_RE = re.compile(r"\s+")
REPOST_PREFIX_RE = re.compile(
    r"^RT\s+@[A-Za-z0-9_]{1,15}\s*:\s*", re.IGNORECASE
)
STOPWORDS = {
    "about",
    "after",
    "again",
    "also",
    "and",
    "are",
    "been",
    "before",
    "but",
    "can",
    "could",
    "from",
    "have",
    "here",
    "into",
    "just",
    "like",
    "more",
    "new",
    "not",
    "now",
    "one",
    "only",
    "our",
    "out",
    "over",
    "really",
    "that",
    "the",
    "their",
    "there",
    "they",
    "this",
    "today",
    "was",
    "were",
    "what",
    "when",
    "where",
    "which",
    "who",
    "will",
    "with",
    "would",
    "you",
    "your",
}
CLUSTER_GENERIC = {
    "chain",
    "coin",
    "crypto",
    "hood",
    "internet",
    "meme",
    "memecoin",
    "noxa",
    "robinhood",
    "token",
    "viral",
}
CHANNEL_REASONS = {
    "bankr_reply": "bankr_reply",
    "bankr_command": "bankr_command",
    "priority_account": "priority_account",
    "key_account": "key_account",
    "narrative_scout": "narrative_scout",
    "meme_account": "meme_account",
    "ecosystem": "ecosystem_source",
    "ecosystem_discovery": "ecosystem_discovery",
    "cat_discovery": "cat_discovery",
    "meme_discovery": "meme_discovery",
}
MONITORED_REPOST_CHANNELS = {
    "bankr_reply",
    "bankr_command",
    "priority_account",
    "key_account",
    "narrative_scout",
    "ecosystem",
    "ecosystem_discovery",
    "cat_discovery",
    "meme_discovery",
    "meme_account",
}


def _discovery_bucket(post: SocialPost) -> str:
    if post.source_channel == "meme_account":
        return "fixed_account"
    prefix = "noxa-radar:meme_discovery:"
    for tag in post.matched_rule_tags:
        if tag.startswith(prefix):
            return tag[len(prefix) :].strip().lower()
    return ""


def extract_terms(post: SocialPost) -> tuple[str, ...]:
    values: list[str] = [f"#{value.lower()}" for value in post.hashtags]
    text = MENTION_RE.sub(
        " ", URL_RE.sub(" ", f"{post.text} {post.referenced_text}")
    )
    for match in TERM_RE.finditer(text):
        value = match.group(0).lower()
        if value.startswith("#") or value not in STOPWORDS:
            values.append(value)
    return tuple(dict.fromkeys(values))


def _cluster_terms(post: SocialPost) -> set[str]:
    return {
        term
        for term in extract_terms(post)
        if term.lstrip("#") not in CLUSTER_GENERIC
    }


def _trend_matches(posts: Iterable[SocialPost], trend: Trend) -> bool:
    trend_post = SocialPost(
        post_id="trend",
        author="trend",
        text=trend.name,
        created_at=0,
        fetched_at=0,
    )
    trend_terms = _cluster_terms(trend_post)
    if not trend_terms:
        return False
    for post in posts:
        terms = _cluster_terms(post)
        shared = terms & trend_terms
        if len(shared) >= 2 or any(term.startswith("#") for term in shared):
            return True
        if any(len(term) >= 7 for term in shared):
            return True
    return False


def _title(post: SocialPost) -> str:
    source_text = REPOST_PREFIX_RE.sub("", post.text)
    text = SPACE_RE.sub(" ", MENTION_RE.sub("", URL_RE.sub("", source_text))).strip()
    return text[:96] or f"@{post.author}"


def _candidate_terms(posts: list[SocialPost]) -> tuple[str, ...]:
    counter: Counter[str] = Counter()
    for post in posts:
        counter.update(extract_terms(post))
    ordered = sorted(
        counter,
        key=lambda term: (
            term.lstrip("#") in CLUSTER_GENERIC,
            -counter[term],
            -len(term),
            term,
        ),
    )
    return tuple(ordered[:8])


class HotspotDetector:
    def __init__(
        self,
        rules: DetectionRules,
        fast_accounts: Iterable[str],
        watch_accounts: Iterable[str] = (),
        material_processor: MaterialProcessor | None = None,
        variant_policy: VariantPolicy | None = None,
    ) -> None:
        self.rules = rules
        self.fast_accounts = {account.lower() for account in fast_accounts}
        self.watched_accounts = self.fast_accounts | {
            account.lower() for account in watch_accounts
        }
        self.material_processor = material_processor or MaterialProcessor()
        self.variant_policy = variant_policy or VariantPolicy()

    def detect(
        self,
        posts: Iterable[SocialPost],
        trends: Iterable[Trend],
        now: int,
    ) -> list[Candidate]:
        recent = sorted(
            [
            post
            for post in posts
            if (
                not post.is_repost
                or post.author.lower() in self.watched_accounts
                or post.source_channel in MONITORED_REPOST_CHANNELS
            )
            and 0 <= now - post.created_at <= self.rules.freshness_seconds
            ],
            key=lambda post: (post.created_at, post.post_id),
            reverse=True,
        )
        candidates: list[Candidate] = []
        trend_list = list(trends)
        for post in recent:
            channel_reason = CHANNEL_REASONS.get(post.source_channel)
            reasons = [
                channel_reason
                or ("watched_repost" if post.is_repost else "new_post")
            ]
            if post.is_repost and "watched_repost" not in reasons:
                reasons.append("watched_repost")
            if post.author.lower() in self.fast_accounts:
                reasons.append("fast_account")
            if post.engagement_burst:
                reasons.append("engagement_burst")
            if any(_trend_matches((post,), trend) for trend in trend_list):
                reasons.append("x_trending")
            discovery_bucket = _discovery_bucket(post)
            if discovery_bucket:
                reasons.append(f"meme_rule_{discovery_bucket}")
            terms = _candidate_terms([post])
            title = _title(post)
            material = self.material_processor.process(post)
            variant_decision = (
                self.variant_policy.decide(post, material)
                if material.action == "launch"
                else None
            )
            variants = (
                self.variant_policy.plan(post, material, variant_decision)
                if variant_decision
                else ()
            )
            if material.category == "cat" and material.action == "launch":
                reasons.append("cat_fast_lane")
            inherited_bankr_reply = (
                post.source_channel == "bankr_command"
                and post.event_type == "reply"
                and post.referenced_post_id
                and not re.search(
                    r"\$(?!ETH\b)[A-Za-z][A-Za-z0-9_]{1,14}\b|"
                    r"\b(?:launch|deploy|create)\b",
                    post.text,
                    re.IGNORECASE,
                )
            )
            canonical_post_id = (
                (
                    "bankr-thread:"
                    + (post.conversation_id or post.referenced_post_id)
                    if post.conversation_id or post.referenced_post_id
                    else f"bankr-ca:{material.token_address.lower()}"
                )
                if material.trigger == "bankr_ca_reply"
                else "bankr-thread:" + (post.conversation_id or post.post_id)
                if material.trigger == "bankr_media_request"
                else post.referenced_post_id
                if (
                    post.event_type in {"quote", "repost"}
                    or inherited_bankr_reply
                )
                and post.referenced_post_id
                else post.post_id
            )
            candidate = Candidate(
                candidate_id=hashlib.sha256(
                    canonical_post_id.encode("ascii")
                ).hexdigest()[:20],
                title=title,
                terms=terms,
                state="ready" if material.action == "launch" else "ignored",
                reasons=tuple(reasons),
                source_posts=(post,),
                first_seen_at=post.fetched_at,
                last_seen_at=post.fetched_at,
                suggested_name=material.name,
                suggested_symbol=material.symbol,
                category=material.category,
                description=material.description,
                selected_image_url=material.selected_image_url,
                selected_media_url=material.selected_media_url,
                selected_media_type=material.selected_media_type,
                image_strategy=material.image_strategy,
                auto_action=material.action,
                skip_reason=material.skip_reason,
                canonical_post_id=canonical_post_id,
                source_token_address=material.token_address,
                media_fingerprint=material.media_fingerprint,
                visual_text=material.visual_text,
                visual_subject=material.visual_subject,
                discovery_bucket=discovery_bucket,
                variant_plan=tuple(item.public_dict() for item in variants),
                variant_policy=(
                    variant_decision.public_dict() if variant_decision else {}
                ),
            )
            candidates.append(candidate)
        return sorted(
            candidates,
            key=lambda item: (-item.last_seen_at, item.candidate_id),
        )
