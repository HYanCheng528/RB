from __future__ import annotations

import unittest

from hotspot_radar.config import DetectionRules
from hotspot_radar.detector import HotspotDetector
from hotspot_radar.models import SocialPost, Trend


def post(
    post_id: str,
    author: str,
    text: str,
    *,
    created_at: int = 990,
    burst: bool = False,
    is_repost: bool = False,
    source_channel: str = "discovery",
    event_type: str = "post",
    referenced_post_id: str = "",
) -> SocialPost:
    return SocialPost(
        post_id=post_id,
        author=author,
        text=text,
        created_at=created_at,
        fetched_at=1_000,
        engagement_burst=burst,
        is_repost=is_repost,
        source_channel=source_channel,
        event_type=event_type,
        referenced_post_id=referenced_post_id,
    )


class HotspotDetectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = DetectionRules(freshness_seconds=120)

    def test_fast_account_is_ready_on_first_post(self):
        detector = HotspotDetector(self.rules, ["vladtenev"])
        candidates = detector.detect(
            [
                post(
                    "1",
                    "vladtenev",
                    "Most companies build products. Today we build a head start "
                    "for American children.",
                    source_channel="priority_account",
                )
            ],
            [],
            1_000,
        )
        self.assertEqual(candidates[0].state, "ready")
        self.assertEqual(
            candidates[0].reasons,
            ("priority_account", "fast_account"),
        )
        self.assertEqual(candidates[0].suggested_name, "A Head Start")

    def test_two_accounts_are_emitted_without_waiting_for_confirmation(self):
        detector = HotspotDetector(self.rules, [])
        candidates = detector.detect(
            [
                post("1", "youtube", "Cat videos are the backbone of the internet"),
                post("2", "culture", "The internet backbone is cat videos"),
            ],
            [],
            1_000,
        )
        self.assertEqual(len(candidates), 2)
        self.assertTrue(all(item.state == "ready" for item in candidates))

    def test_unrelated_long_tail_post_is_ignored(self):
        detector = HotspotDetector(self.rules, [])
        candidate = detector.detect(
            [post("1", "small", "Tiny penguin visits the trading floor")],
            [],
            1_000,
        )[0]
        self.assertEqual(candidate.state, "ignored")
        self.assertEqual(candidate.skip_reason, "no_concrete_meme_object")

    def test_engagement_burst_does_not_override_material_gate(self):
        detector = HotspotDetector(self.rules, [])
        candidate = detector.detect(
            [post("1", "small", "Laser Eyes Cult returns", burst=True)],
            [],
            1_000,
        )[0]
        self.assertEqual(candidate.state, "ignored")
        self.assertEqual(candidate.reasons, ("new_post", "engagement_burst"))

    def test_trend_match_is_only_an_extra_label(self):
        detector = HotspotDetector(self.rules, [])
        candidate = detector.detect(
            [post("1", "small", "Cat Videos take over the internet")],
            [Trend(name="Cat Videos", country="US")],
            1_000,
        )[0]
        self.assertEqual(candidate.state, "ignored")
        self.assertIn("x_trending", candidate.reasons)

    def test_stale_post_is_dropped(self):
        detector = HotspotDetector(self.rules, [])
        candidates = detector.detect(
            [post("1", "old", "Old meme", created_at=800)],
            [],
            1_000,
        )
        self.assertEqual(candidates, [])

    def test_watched_account_repost_is_ready_immediately(self):
        detector = HotspotDetector(self.rules, ["vladtenev"], ["youtube"])
        candidate = detector.detect(
            [
                post(
                    "1",
                    "youtube",
                    "RT @creator: This cat should run",
                    is_repost=True,
                    source_channel="key_account",
                )
            ],
            [],
            1_000,
        )[0]
        self.assertEqual(candidate.state, "ready")
        self.assertEqual(
            candidate.reasons,
            ("key_account", "watched_repost", "cat_fast_lane"),
        )
        self.assertNotIn("RT", candidate.title)

    def test_fast_account_repost_keeps_priority_label(self):
        detector = HotspotDetector(self.rules, ["vladtenev"])
        candidate = detector.detect(
            [post("1", "vladtenev", "RT @creator: New mascot", is_repost=True)],
            [],
            1_000,
        )[0]
        self.assertEqual(candidate.reasons, ("watched_repost", "fast_account"))

    def test_untracked_account_repost_is_dropped(self):
        detector = HotspotDetector(self.rules, ["vladtenev"], ["youtube"])
        candidates = detector.detect(
            [post("1", "random", "RT @creator: Old copy", is_repost=True)],
            [],
            1_000,
        )
        self.assertEqual(candidates, [])

    def test_narrative_scout_repost_is_ready_immediately(self):
        detector = HotspotDetector(self.rules, ["vladtenev"], ["youtube"])
        candidate = detector.detect(
            [
                post(
                    "1",
                    "haze0x",
                    "RT @creator: This cat should run",
                    is_repost=True,
                    source_channel="narrative_scout",
                )
            ],
            [],
            1_000,
        )[0]

        self.assertEqual(
            candidate.reasons,
            ("narrative_scout", "watched_repost", "cat_fast_lane"),
        )

    def test_quotes_and_reposts_share_the_original_candidate(self):
        detector = HotspotDetector(self.rules, ["vladtenev"], ["youtube"])
        candidates = detector.detect(
            [
                post(
                    "quote-1",
                    "vladtenev",
                    "This cat should run",
                    source_channel="priority_account",
                    event_type="quote",
                    referenced_post_id="original-1",
                ),
                post(
                    "repost-1",
                    "youtube",
                    "RT @creator: This cat should run",
                    is_repost=True,
                    source_channel="key_account",
                    event_type="repost",
                    referenced_post_id="original-1",
                ),
            ],
            [],
            1_000,
        )

        self.assertEqual(len(candidates), 2)
        self.assertEqual(
            {candidate.canonical_post_id for candidate in candidates},
            {"original-1"},
        )
        self.assertEqual(len({candidate.candidate_id for candidate in candidates}), 1)

    def test_contentless_bankr_reply_inherits_the_original_candidate(self):
        detector = HotspotDetector(self.rules, [])
        original = SocialPost(
            post_id="original-command",
            author="launcher",
            text="@bankrbot launch $FORCE on robinhood chain",
            created_at=990,
            fetched_at=1_000,
            source_channel="bankr_command",
        )
        reply = SocialPost(
            post_id="reply-command",
            author="amplifier",
            text="@launcher @bankrbot https://example.test/post",
            created_at=995,
            fetched_at=1_000,
            source_channel="bankr_command",
            event_type="reply",
            referenced_post_id=original.post_id,
            referenced_author=original.author,
            referenced_text=original.text,
        )

        candidates = detector.detect([original, reply], [], 1_000)

        self.assertEqual(
            {candidate.canonical_post_id for candidate in candidates},
            {original.post_id},
        )
        self.assertEqual(len({candidate.candidate_id for candidate in candidates}), 1)

    def test_bankr_replies_for_the_same_ca_share_one_candidate(self):
        detector = HotspotDetector(self.rules, [])
        address = "0x1111111111111111111111111111111111111111"
        replies = [
            SocialPost(
                post_id=str(index),
                author="bankrbot",
                text=f"$TRITON is live. contract: {address}",
                created_at=990 + index,
                fetched_at=1_000,
                source_channel="bankr_reply",
                event_type="reply",
                is_reply=True,
            )
            for index in (1, 2)
        ]

        candidates = detector.detect(replies, [], 1_000)

        self.assertEqual(len(candidates), 2)
        self.assertEqual(
            {candidate.canonical_post_id for candidate in candidates},
            {f"bankr-ca:{address.lower()}"},
        )
        self.assertEqual(len({candidate.candidate_id for candidate in candidates}), 1)


if __name__ == "__main__":
    unittest.main()
