from __future__ import annotations

from dataclasses import asdict, dataclass

from .material import MaterialDecision
from .models import SocialPost


@dataclass(frozen=True)
class LaunchVariant:
    index: int
    name: str
    symbol: str
    treatment: str
    image_strategy: str
    delay_seconds: int
    wave: int = 1
    wallet_position: int = 1

    def public_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class VariantDecision:
    profile: str
    wallet_count: int
    cadence_seconds: tuple[int, ...]
    variant_count: int

    def public_dict(self) -> dict[str, object]:
        return asdict(self)


class VariantPolicy:
    """Create a fixed, configurable release plan using distinct wallet slots."""

    def __init__(self, count: int = 1, interval_seconds: int = 30) -> None:
        if not 1 <= count <= 10:
            raise ValueError("variant count must be between 1 and 10")
        if interval_seconds < 0:
            raise ValueError("variant interval cannot be negative")
        self.variant_count = count
        self.interval_seconds = interval_seconds

    def decide(
        self,
        post: SocialPost,
        material: MaterialDecision,
    ) -> VariantDecision:
        del post, material
        cadence = tuple(
            index * self.interval_seconds for index in range(self.variant_count)
        )
        return VariantDecision(
            profile="fixed_release",
            wallet_count=self.variant_count,
            cadence_seconds=cadence,
            variant_count=self.variant_count,
        )

    def count(self, post: SocialPost, material: MaterialDecision) -> int:
        return self.decide(post, material).variant_count

    def plan(
        self,
        post: SocialPost,
        material: MaterialDecision,
        decision: VariantDecision | None = None,
    ) -> tuple[LaunchVariant, ...]:
        decision = decision or self.decide(post, material)
        return tuple(
            LaunchVariant(
                index=index,
                name=material.name,
                symbol=material.symbol,
                treatment="original" if index == 1 else "alternate_visual",
                image_strategy=(
                    material.image_strategy if index == 1 else "alternate_visual"
                ),
                delay_seconds=decision.cadence_seconds[index - 1],
                wallet_position=index,
            )
            for index in range(1, decision.variant_count + 1)
        )
