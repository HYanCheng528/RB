from __future__ import annotations

from dataclasses import asdict, dataclass

from .config import HeatRules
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
    heat_gate: str = ""

    def public_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class VariantDecision:
    profile: str
    wallet_count: int
    cadence_seconds: tuple[int, ...]
    variant_count: int
    heat_gated_count: int

    def public_dict(self) -> dict[str, object]:
        return asdict(self)


class VariantPolicy:
    """Apply the configured source-specific multi-launch rules."""

    def __init__(
        self,
        heat_rules: HeatRules | None = None,
        always_three_accounts: tuple[str, ...] = (),
    ) -> None:
        self.heat_rules = heat_rules or HeatRules()
        self.always_three_accounts = {
            account.lower() for account in always_three_accounts
        }

    def _always_three(self, post: SocialPost) -> bool:
        involved = {
            post.author.lower(),
            post.referenced_author.lower(),
            *(mention.lower() for mention in post.mentions),
        }
        involved.discard("")
        return bool(involved & self.always_three_accounts)

    def decide(
        self,
        post: SocialPost,
        material: MaterialDecision,
    ) -> VariantDecision:
        if material.trigger in {"bankr_media_request", "bankr_ca_reply"}:
            return VariantDecision(
                profile="bankr_two",
                wallet_count=2,
                cadence_seconds=(0, self.heat_rules.early_delay_seconds),
                variant_count=2,
                heat_gated_count=0,
            )
        if self._always_three(post):
            profile = "robinhood_or_launchpad_three"
            heat_gated_count = 0
        elif material.category == "cat":
            profile = "cat_two_plus_heat_third"
            heat_gated_count = 1
        else:
            profile = "meme_heat_gated_followups"
            heat_gated_count = 2
        return VariantDecision(
            profile=profile,
            wallet_count=3,
            cadence_seconds=(
                0,
                self.heat_rules.early_delay_seconds,
                self.heat_rules.sustained_delay_seconds,
            ),
            variant_count=3,
            heat_gated_count=heat_gated_count,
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
        if decision.profile == "bankr_two":
            return (
                LaunchVariant(
                    index=1,
                    name=material.name,
                    symbol=material.symbol,
                    treatment="bankr_source_first",
                    image_strategy=material.image_strategy,
                    delay_seconds=0,
                    wave=1,
                    wallet_position=1,
                ),
                LaunchVariant(
                    index=2,
                    name=material.name,
                    symbol=material.symbol,
                    treatment="bankr_source_alternate_visual",
                    image_strategy="alternate_visual",
                    delay_seconds=decision.cadence_seconds[1],
                    wave=2,
                    wallet_position=2,
                ),
            )
        heat_gates = {
            "robinhood_or_launchpad_three": ("", "", ""),
            "cat_two_plus_heat_third": ("", "", "sustained"),
            "meme_heat_gated_followups": ("", "early", "sustained"),
        }[decision.profile]
        return (
            LaunchVariant(
                index=1,
                name=material.name,
                symbol=material.symbol,
                treatment="literal_fast_path",
                image_strategy=material.image_strategy,
                delay_seconds=decision.cadence_seconds[0],
                wave=1,
                wallet_position=1,
            ),
            LaunchVariant(
                index=2,
                name=material.name,
                symbol=material.symbol,
                treatment="same_name_alternate_visual",
                image_strategy="alternate_visual",
                delay_seconds=decision.cadence_seconds[1],
                wave=2,
                wallet_position=2,
                heat_gate=heat_gates[1],
            ),
            LaunchVariant(
                index=3,
                name=material.name,
                symbol=material.symbol,
                treatment="continued_heat_alternate_visual",
                image_strategy="continued_heat_visual",
                delay_seconds=decision.cadence_seconds[2],
                wave=3,
                wallet_position=3,
                heat_gate=heat_gates[2],
            ),
        )
