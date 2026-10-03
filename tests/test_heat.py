from __future__ import annotations

import unittest

from hotspot_radar.heat import HeatObservation, HeatPolicy


def observation(
    *,
    observed_at: int,
    likes: int,
    reposts: int = 0,
    quotes: int = 0,
) -> HeatObservation:
    return HeatObservation(
        post_id="123",
        author="source",
        created_at=1_000,
        observed_at=observed_at,
        likes=likes,
        reposts=reposts,
        quotes=quotes,
    )


class HeatPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = HeatPolicy()

    def test_likes_can_unlock_the_second_version(self):
        decision = self.policy.decide(
            "early",
            observation(observed_at=1_025, likes=10),
            observation(observed_at=1_005, likes=1),
        )
        self.assertTrue(decision.passed)
        self.assertEqual(decision.like_delta, 9)

    def test_one_like_is_not_enough_for_the_second_version(self):
        decision = self.policy.decide(
            "early",
            observation(observed_at=1_025, likes=2),
            observation(observed_at=1_005, likes=1),
        )
        self.assertFalse(decision.passed)

    def test_one_new_repost_unlocks_the_second_version(self):
        decision = self.policy.decide(
            "early",
            observation(observed_at=1_025, likes=0, reposts=1),
            observation(observed_at=1_005, likes=0),
        )
        self.assertTrue(decision.passed)

    def test_fresh_root_can_use_absolute_heat_when_initial_snapshot_was_late(self):
        stopped = self.policy.decide(
            "sustained",
            observation(observed_at=1_090, likes=12, reposts=1),
            observation(observed_at=1_025, likes=12, reposts=1),
        )
        continued = self.policy.decide(
            "sustained",
            observation(observed_at=1_090, likes=18, reposts=1),
            observation(observed_at=1_025, likes=12, reposts=1),
        )
        self.assertTrue(stopped.passed)
        self.assertTrue(stopped.absolute_passed)
        self.assertTrue(continued.passed)

    def test_old_root_cannot_pass_on_stale_absolute_totals(self):
        decision = self.policy.decide(
            "sustained",
            observation(observed_at=2_000, likes=100, reposts=20),
            observation(observed_at=1_900, likes=100, reposts=20),
        )
        self.assertFalse(decision.passed)
        self.assertFalse(decision.absolute_passed)


if __name__ == "__main__":
    unittest.main()
