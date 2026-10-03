from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Mapping

from .config import HeatRules
from .models import SocialPost


@dataclass(frozen=True)
class HeatObservation:
    post_id: str
    author: str
    created_at: int
    observed_at: int
    likes: int
    reposts: int
    quotes: int
    replies: int = 0
    views: int = 0

    @property
    def age_seconds(self) -> int:
        return max(5, self.observed_at - self.created_at)

    @property
    def spread(self) -> int:
        return self.reposts + self.quotes

    @property
    def like_rate(self) -> float:
        return self.likes / self.age_seconds

    @property
    def spread_rate(self) -> float:
        return self.spread / self.age_seconds

    @classmethod
    def from_post(cls, post: SocialPost) -> HeatObservation:
        return cls(
            post_id=post.post_id,
            author=post.author.lower(),
            created_at=post.created_at,
            observed_at=post.fetched_at,
            likes=post.likes,
            reposts=post.reposts,
            quotes=post.quotes,
            replies=post.replies,
            views=post.views,
        )

    @classmethod
    def from_source_post(cls, post: SocialPost) -> HeatObservation:
        if post.event_type in {"quote", "repost"} and post.referenced_post_id:
            return cls(
                post_id=post.referenced_post_id,
                author=(post.referenced_author or post.author).lower(),
                created_at=post.referenced_created_at or post.created_at,
                observed_at=post.fetched_at,
                likes=post.referenced_likes,
                reposts=post.referenced_reposts,
                quotes=post.referenced_quotes,
                replies=post.referenced_replies,
                views=post.referenced_views,
            )
        return cls.from_post(post)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> HeatObservation:
        if (
            str(value.get("event_type", "")) in {"quote", "repost"}
            and value.get("referenced_post_id")
        ):
            return cls(
                post_id=str(value.get("referenced_post_id", "")),
                author=str(
                    value.get("referenced_author") or value.get("author", "")
                ).lower(),
                created_at=int(
                    value.get("referenced_created_at")
                    or value.get("created_at", 0)
                    or 0
                ),
                observed_at=int(
                    value.get("observed_at", value.get("fetched_at", 0)) or 0
                ),
                likes=int(value.get("referenced_likes", 0) or 0),
                reposts=int(value.get("referenced_reposts", 0) or 0),
                quotes=int(value.get("referenced_quotes", 0) or 0),
                replies=int(value.get("referenced_replies", 0) or 0),
                views=int(value.get("referenced_views", 0) or 0),
            )
        return cls(
            post_id=str(value.get("post_id", "")),
            author=str(value.get("author", "")).lower(),
            created_at=int(value.get("created_at", 0) or 0),
            observed_at=int(
                value.get("observed_at", value.get("fetched_at", 0)) or 0
            ),
            likes=int(value.get("likes", 0) or 0),
            reposts=int(value.get("reposts", 0) or 0),
            quotes=int(value.get("quotes", 0) or 0),
            replies=int(value.get("replies", 0) or 0),
            views=int(value.get("views", 0) or 0),
        )

    def public_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value.update(
            {
                "age_seconds": self.age_seconds,
                "spread": self.spread,
                "like_rate": self.like_rate,
                "spread_rate": self.spread_rate,
            }
        )
        return value


@dataclass(frozen=True)
class HeatDecision:
    passed: bool
    stage: str
    reason: str
    like_delta: int
    spread_delta: int
    required_like_delta: int
    required_spread_delta: int
    absolute_passed: bool
    required_absolute_likes: int
    required_absolute_spread: int
    observation: HeatObservation

    def public_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["observation"] = self.observation.public_dict()
        return value


class HeatPolicy:
    """Use fresh increments, with a small absolute fallback for new root posts."""

    def __init__(self, rules: HeatRules | None = None) -> None:
        self.rules = rules or HeatRules()

    def decide(
        self,
        stage: str,
        current: HeatObservation,
        previous: HeatObservation,
    ) -> HeatDecision:
        like_delta = max(0, current.likes - previous.likes)
        spread_delta = max(0, current.spread - previous.spread)

        if stage == "early":
            required_like_delta = self.rules.early_like_delta
            required_spread_delta = self.rules.early_spread_delta
            required_absolute_likes = self.rules.early_absolute_likes
            required_absolute_spread = self.rules.early_absolute_spread
            increment_passed = (
                like_delta >= required_like_delta
                or spread_delta >= required_spread_delta
            )
        elif stage == "sustained":
            required_like_delta = self.rules.sustained_like_delta
            required_spread_delta = self.rules.sustained_spread_delta
            required_absolute_likes = self.rules.sustained_absolute_likes
            required_absolute_spread = self.rules.sustained_absolute_spread
            increment_passed = (
                like_delta >= required_like_delta
                or spread_delta >= required_spread_delta
            )
        else:
            raise ValueError(f"unknown heat gate stage: {stage}")

        absolute_passed = bool(
            current.created_at > 0
            and current.age_seconds <= self.rules.absolute_max_age_seconds
            and (
                current.likes >= required_absolute_likes
                or current.spread >= required_absolute_spread
            )
        )
        passed = increment_passed or absolute_passed
        reason = (
            f"{stage}_increment_passed"
            if increment_passed
            else f"{stage}_absolute_passed"
            if absolute_passed
            else f"{stage}_heat_insufficient"
        )

        return HeatDecision(
            passed=passed,
            stage=stage,
            reason=reason,
            like_delta=like_delta,
            spread_delta=spread_delta,
            required_like_delta=required_like_delta,
            required_spread_delta=required_spread_delta,
            absolute_passed=absolute_passed,
            required_absolute_likes=required_absolute_likes,
            required_absolute_spread=required_absolute_spread,
            observation=current,
        )
