from __future__ import annotations

import unittest

from hotspot_radar.material import MaterialDecision
from hotspot_radar.models import SocialPost
from hotspot_radar.variants import VariantPolicy


def post(author: str = "source", **values) -> SocialPost:
    return SocialPost(
        post_id="source-1",
        author=author,
        text="A meme called Head Start",
        created_at=1,
        fetched_at=1,
        source_channel="meme_discovery",
        **values,
    )


def material(category: str = "general", trigger: str = "") -> MaterialDecision:
    return MaterialDecision(
        action="launch",
        category=category,
        name="A Head Start" if category == "general" else "Internet Cat",
        symbol="HEADSTART" if category == "general" else "CAT",
        description="Meme",
        selected_image_url="",
        image_strategy="generated_text_card",
        trigger=trigger,
    )


class VariantPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = VariantPolicy(always_three_accounts=("vladtenev", "flapdotsh"))

    def test_robinhood_or_launchpad_involvement_gets_three_without_gates(self):
        decision = self.policy.decide(post("vladtenev"), material())
        plan = self.policy.plan(post("vladtenev"), material(), decision)

        self.assertEqual(decision.profile, "robinhood_or_launchpad_three")
        self.assertEqual(decision.heat_gated_count, 0)
        self.assertEqual([item.heat_gate for item in plan], ["", "", ""])

    def test_launchpad_mention_also_counts_as_involvement(self):
        source = post(mentions=("flapdotsh",))
        decision = self.policy.decide(source, material())
        self.assertEqual(decision.profile, "robinhood_or_launchpad_three")

    def test_cat_gets_two_versions_then_a_sustained_heat_gate(self):
        decision = self.policy.decide(post(), material("cat"))
        plan = self.policy.plan(post(), material("cat"), decision)

        self.assertEqual(decision.profile, "cat_two_plus_heat_third")
        self.assertEqual(decision.heat_gated_count, 1)
        self.assertEqual([item.heat_gate for item in plan], ["", "", "sustained"])

    def test_other_meme_followups_both_require_heat(self):
        decision = self.policy.decide(post(), material())
        plan = self.policy.plan(post(), material(), decision)

        self.assertEqual(decision.profile, "meme_heat_gated_followups")
        self.assertEqual(decision.heat_gated_count, 2)
        self.assertEqual([item.heat_gate for item in plan], ["", "early", "sustained"])

    def test_all_plans_keep_three_distinct_wallets_and_short_cadence(self):
        plan = self.policy.plan(post(), material())
        self.assertEqual([item.wallet_position for item in plan], [1, 2, 3])
        self.assertEqual([item.delay_seconds for item in plan], [0, 25, 90])

    def test_bankr_media_and_ca_reply_are_each_exactly_one_version(self):
        for trigger in ("bankr_media_request", "bankr_ca_reply"):
            source = post("vladtenev")
            decision = self.policy.decide(source, material(trigger=trigger))
            plan = self.policy.plan(source, material(trigger=trigger), decision)
            self.assertEqual(decision.profile, "bankr_single")
            self.assertEqual(decision.wallet_count, 1)
            self.assertEqual(decision.variant_count, 1)
            self.assertEqual(len(plan), 1)
            self.assertEqual(plan[0].wallet_position, 1)


if __name__ == "__main__":
    unittest.main()
