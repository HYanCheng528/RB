from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hotspot_radar.config import DetectionRules
from hotspot_radar.models import Candidate, MediaAsset, SocialPost
from hotspot_radar.storage import HotspotStore


def post(reposts: int, fetched_at: int) -> SocialPost:
    return SocialPost(
        post_id="123",
        author="source",
        text="Cat videos are the backbone",
        created_at=990,
        fetched_at=fetched_at,
        reposts=reposts,
        quotes=1,
    )


class HotspotStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.store = HotspotStore(str(Path(self.temp.name) / "hotspot.db"))

    def tearDown(self) -> None:
        self.store.close()
        self.temp.cleanup()

    def test_marks_metric_delta_as_burst(self):
        rules = DetectionRules(engagement_repost_quote_delta=20)
        self.store.upsert_posts([post(1, 1_000)], rules)
        updated = self.store.upsert_posts([post(25, 1_030)], rules)
        self.assertTrue(updated[0].engagement_burst)

    def test_approval_only_writes_manual_outbox(self):
        social = SocialPost(
            **{
                **post(25, 1_030).__dict__,
                "url": "https://x.com/source/status/123",
                "media_urls": ("https://img.test/outer.jpg",),
                "event_type": "quote",
                "referenced_post_id": "122",
                "referenced_author": "origin",
                "referenced_text": "Original cat caption",
                "referenced_url": "https://x.com/origin/status/122",
                "referenced_media_urls": ("https://img.test/original.jpg",),
                "referenced_created_at": 980,
                "referenced_likes": 8,
                "referenced_reposts": 2,
                "referenced_quotes": 1,
            }
        )
        candidate = Candidate(
            candidate_id="a" * 20,
            title=social.text,
            terms=("cat", "videos"),
            state="ready",
            reasons=("new_post",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_030,
            suggested_name="Cat Videos",
            suggested_symbol="CAT",
        )
        self.store.upsert_candidates([candidate])
        proposal = self.store.approve(candidate.candidate_id, 1_100)
        self.assertEqual(proposal["publisher"], "dry_run")
        self.assertEqual(proposal["description"], "Original cat caption")
        self.assertEqual(
            proposal["image_candidates"],
            ["https://img.test/original.jpg", "https://img.test/outer.jpg"],
        )
        self.assertEqual(proposal["source_posts"][0]["created_at"], 990)
        self.assertEqual(proposal["source_posts"][0]["reposts"], 25)
        self.assertEqual(proposal["source_posts"][0]["referenced_post_id"], "122")
        self.assertEqual(proposal["source_posts"][0]["referenced_created_at"], 980)
        self.assertEqual(proposal["source_posts"][0]["referenced_likes"], 8)
        self.assertEqual(
            proposal["source_urls"],
            [
                "https://x.com/source/status/123",
                "https://x.com/origin/status/122",
            ],
        )
        self.assertEqual(self.store.candidate(candidate.candidate_id)["state"], "approved")
        self.assertEqual(self.store.outbox()[0]["status"], "awaiting_publisher")

    def test_bankr_ca_reply_does_not_inherit_the_original_image(self):
        social = SocialPost(
            post_id="bankr-reply",
            author="bankrbot",
            text=(
                "Token: Reply Coin CA: "
                "0x1111111111111111111111111111111111111111"
            ),
            created_at=1_000,
            fetched_at=1_001,
            event_type="reply",
            is_reply=True,
            referenced_media_urls=("https://img.test/original.jpg",),
        )
        candidate = Candidate(
            candidate_id="bankr-reply-card",
            title="Reply Coin",
            terms=("reply", "coin"),
            state="ready",
            reasons=("bankr_reply",),
            source_posts=(social,),
            first_seen_at=1_001,
            last_seen_at=1_001,
            suggested_name="Reply Coin",
            suggested_symbol="REPLYCOIN",
            image_strategy="bankr_reply_text_card",
            auto_action="launch",
        )
        self.store.upsert_candidates([candidate])
        proposal = self.store.approve(candidate.candidate_id, 1_002)
        self.assertEqual(proposal["image_candidates"], [])
        self.assertEqual(proposal["selected_image_url"], "")

    def test_underfunded_job_can_be_reassigned_and_reprepared(self):
        social = SocialPost(
            post_id="funding-source",
            author="source",
            text="A meme called Funding",
            created_at=1_000,
            fetched_at=1_000,
        )
        candidate = Candidate(
            candidate_id="funding-candidate",
            title=social.text,
            terms=("funding",),
            state="ready",
            reasons=("new_post",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Funding",
            suggested_symbol="FUNDING",
            auto_action="launch",
            canonical_post_id=social.post_id,
        )
        self.store.upsert_candidates([candidate])
        self.store.enqueue_variants(
            candidate.candidate_id,
            1_001,
            assignments=(("wallet-01", "0x01"),),
            publisher_mode="portal",
        )
        job = self.store.claim_due_launch_job(1_001)
        assert job is not None
        prepared = {
            **job,
            "metadata_cid": "old-cid",
            "calldata": "0xdeadbeef",
            "token_address": "0xold",
        }
        self.store.update_launch_job(
            int(job["job_id"]),
            status="prepared",
            proposal=prepared,
            now=1_002,
        )
        self.store.reassign_launch_job(
            int(job["job_id"]),
            wallet_slot="wallet-02",
            wallet_address="0x02",
            now=1_003,
            error="wallet-01 underfunded",
        )
        reassigned = self.store.launch_job_with_status("queued")
        assert reassigned is not None
        self.assertEqual(reassigned["wallet_slot"], "wallet-02")
        self.assertEqual(reassigned["wallet_address"], "0x02")
        self.assertNotIn("metadata_cid", reassigned)
        self.assertNotIn("calldata", reassigned)
        self.assertEqual(reassigned["token_address"], "")

    def test_prune_removes_terminal_candidate_jobs_before_candidate(self):
        social = SocialPost(
            post_id="stale-source",
            author="source",
            text="A stale meme",
            created_at=1_000,
            fetched_at=1_000,
        )
        candidate = Candidate(
            candidate_id="stale-candidate",
            title=social.text,
            terms=("stale",),
            state="ready",
            reasons=("new_post",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Stale",
            suggested_symbol="STALE",
            auto_action="launch",
            canonical_post_id=social.post_id,
        )
        self.store.upsert_posts([social], DetectionRules())
        self.store.upsert_candidates([candidate])
        self.store.enqueue_variants(
            candidate.candidate_id,
            1_001,
            assignments=(("wallet-01", "0x01"),),
            publisher_mode="portal",
        )
        self.store.cancel_launch_jobs_from(
            candidate.candidate_id,
            1,
            now=1_002,
            reason="stale test",
        )

        self.store.prune(2_000)

        self.assertIsNone(self.store.candidate(candidate.candidate_id))
        self.assertEqual(self.store.outbox(), [])

    def test_recent_exact_material_finds_already_queued_candidate(self):
        first = Candidate(
            candidate_id="first-material",
            title="Force",
            terms=("force",),
            state="ready",
            reasons=("bankr_command",),
            source_posts=(post(0, 1_000),),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="FORCE",
            suggested_symbol="FORCE",
            selected_image_url="https://img.test/force.png",
            auto_action="launch",
        )
        second = Candidate(
            candidate_id="second-material",
            title="Force again",
            terms=("force",),
            state="ready",
            reasons=("bankr_command",),
            source_posts=(post(0, 1_010),),
            first_seen_at=1_010,
            last_seen_at=1_010,
            suggested_name="Force",
            suggested_symbol="force",
            selected_image_url="https://img.test/force.png",
            auto_action="launch",
        )
        self.store.upsert_candidates([first, second])
        self.store.enqueue(
            first.candidate_id,
            1_001,
            wallet_slot="wallet-1",
            wallet_address="0x111",
            publisher_mode="portal",
        )

        duplicate = self.store.recent_material_candidate(
            second.public_dict(),
            since=900,
        )

        self.assertIsNotNone(duplicate)
        self.assertEqual(duplicate["candidate_id"], first.candidate_id)

    def test_recent_material_ignores_x_image_format_parameters(self):
        first = Candidate(
            candidate_id="twimg-first",
            title="Hopper",
            terms=("hopper",),
            state="ready",
            reasons=("ecosystem_discovery",),
            source_posts=(post(0, 1_000),),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Hopper",
            suggested_symbol="HOPPER",
            selected_image_url=(
                "https://pbs.twimg.com/media/ABC123?format=jpg&name=large"
            ),
            auto_action="launch",
        )
        second = Candidate(
            candidate_id="twimg-second",
            title="Hopper again",
            terms=("hopper",),
            state="ready",
            reasons=("meme_discovery",),
            source_posts=(post(1, 1_010),),
            first_seen_at=1_010,
            last_seen_at=1_010,
            suggested_name="Hopper",
            suggested_symbol="HOPPER",
            selected_image_url=(
                "https://pbs.twimg.com/media/ABC123?format=png&name=small"
            ),
            auto_action="launch",
        )
        self.store.upsert_candidates([first, second])
        self.store.enqueue(
            first.candidate_id,
            1_001,
            wallet_slot="wallet-1",
            wallet_address="0x111",
            publisher_mode="portal",
        )

        duplicate = self.store.recent_material_candidate(
            second.public_dict(),
            since=900,
        )

        self.assertIsNotNone(duplicate)
        self.assertEqual(duplicate["candidate_id"], first.candidate_id)

    def test_recent_material_uses_near_perceptual_fingerprint(self):
        first = Candidate(
            candidate_id="fingerprint-first",
            title="First caption",
            terms=("first",),
            state="ready",
            reasons=("meme_discovery",),
            source_posts=(post(0, 1_000),),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Blue Thing",
            suggested_symbol="BLUE",
            selected_image_url="https://img.test/first.jpg",
            media_fingerprint="phash:0123456789abcdef",
            auto_action="launch",
        )
        second = Candidate(
            candidate_id="fingerprint-second",
            title="Different caption",
            terms=("different",),
            state="ready",
            reasons=("meme_discovery",),
            source_posts=(post(0, 1_010),),
            first_seen_at=1_010,
            last_seen_at=1_010,
            suggested_name="Completely Different Name",
            suggested_symbol="DIFFERENT",
            selected_image_url="https://img.test/recompressed.png",
            media_fingerprint="phash:0123456789abcdee",
            auto_action="launch",
        )
        self.store.upsert_candidates([first, second])
        self.store.enqueue(
            first.candidate_id,
            1_001,
            wallet_slot="wallet-1",
            wallet_address="0x111",
            publisher_mode="portal",
        )

        duplicate = self.store.recent_material_candidate(
            second.public_dict(),
            since=900,
        )

        self.assertIsNotNone(duplicate)
        self.assertEqual(duplicate["candidate_id"], first.candidate_id)

    def test_same_visual_from_distinct_authors_is_retained_as_spread(self):
        first_post = SocialPost(
            post_id="spread-a",
            author="author_a",
            text="Meet Bloop",
            created_at=1_000,
            fetched_at=1_000,
        )
        second_post = SocialPost(
            post_id="spread-b",
            author="author_b",
            text="Bloop is everywhere",
            created_at=1_010,
            fetched_at=1_010,
        )
        candidates = [
            Candidate(
                candidate_id="spread-first",
                title="Bloop",
                terms=("bloop",),
                state="ready",
                reasons=("meme_discovery",),
                source_posts=(first_post,),
                first_seen_at=1_000,
                last_seen_at=1_000,
                suggested_name="Bloop",
                suggested_symbol="BLOOP",
                media_fingerprint="phash:1111111111111111",
            ),
            Candidate(
                candidate_id="spread-second",
                title="Bloop again",
                terms=("bloop",),
                state="ready",
                reasons=("meme_discovery",),
                source_posts=(second_post,),
                first_seen_at=1_010,
                last_seen_at=1_010,
                suggested_name="Bloop",
                suggested_symbol="BLOOP",
                media_fingerprint="phash:1111111111111110",
            ),
        ]
        self.store.upsert_candidates(candidates)

        authors = self.store.media_spread_authors(
            candidate_id="spread-first",
            media_fingerprint="phash:1111111111111111",
            since=900,
        )

        self.assertEqual(authors, ("author_a", "author_b"))

    def test_shared_thread_ignored_result_does_not_downgrade_ready_candidate(self):
        ready = Candidate(
            candidate_id="shared-bankr-thread",
            title="Bankr reply",
            terms=("bloop",),
            state="ready",
            reasons=("bankr_reply",),
            source_posts=(post(0, 1_010),),
            first_seen_at=1_010,
            last_seen_at=1_010,
            suggested_name="Bloop",
            suggested_symbol="BLOOP",
            auto_action="launch",
        )
        ignored = Candidate(
            candidate_id="shared-bankr-thread",
            title="Unresolved command",
            terms=("deploy",),
            state="ignored",
            reasons=("bankr_command",),
            source_posts=(post(0, 1_000),),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="",
            suggested_symbol="",
            auto_action="skip",
            skip_reason="bankr_missing_token_identity",
        )

        self.store.upsert_candidates([ready, ignored])

        stored = self.store.candidate(ready.candidate_id)
        assert stored is not None
        self.assertEqual(stored["state"], "ready")
        self.assertEqual(stored["suggested_name"], "Bloop")

    def test_historical_bankr_reply_ca_is_found_without_chain_lookup(self):
        address = "0x1111111111111111111111111111111111111111"
        social = SocialPost(
            post_id="legacy-bankr-reply",
            author="bankrbot",
            text=f"Token: Legacy Coin CA: {address}",
            created_at=1_000,
            fetched_at=1_000,
            source_channel="bankr_command",
            event_type="reply",
            is_reply=True,
        )
        candidate = Candidate(
            candidate_id="legacy-bankr-candidate",
            title="Legacy Coin",
            terms=("legacy",),
            state="ready",
            reasons=("bankr_command",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Legacy Coin",
            suggested_symbol="LEGACY",
            image_strategy="generated_text_card",
            auto_action="launch",
            canonical_post_id=social.post_id,
        )
        self.store.upsert_candidates([candidate])
        self.store.enqueue_variants(
            candidate.candidate_id,
            1_001,
            assignments=(("wallet-01", "0x01"),),
            publisher_mode="portal",
        )
        job = self.store.claim_due_launch_job(1_001)
        assert job is not None
        self.store.complete_launch_job(job, proposal=job, now=1_002)

        self.assertTrue(
            self.store.has_bankr_reply_ca_launch(f"bankr-ca:{address.lower()}")
        )
        self.assertFalse(
            self.store.has_bankr_reply_ca_launch(
                "bankr-ca:0x2222222222222222222222222222222222222222"
            )
        )

    def test_round_trips_source_and_reference_metadata(self):
        social = SocialPost(
            post_id="quote-1",
            author="scout",
            text="Run this",
            created_at=990,
            fetched_at=1_000,
            source_channel="narrative_scout",
            event_type="quote",
            referenced_post_id="original-1",
            referenced_author="original",
            referenced_text="Viral mascot",
            referenced_url="https://x.com/original/status/original-1",
            referenced_media_urls=("https://img.test/1.jpg",),
            referenced_media_assets=(
                MediaAsset(
                    "animated_gif",
                    "https://img.test/1.jpg",
                    playback_url="https://video.test/1.mp4",
                    alt_text="cat dancing",
                ),
            ),
            referenced_created_at=980,
            referenced_likes=8,
            referenced_reposts=2,
            referenced_quotes=1,
            mentions=("bankrbot",),
            expanded_urls=("https://example.test/story",),
        )
        self.store.upsert_posts([social], DetectionRules())
        loaded = self.store.recent_posts(0, 10)[0]
        self.assertEqual(loaded.source_channel, "narrative_scout")
        self.assertEqual(loaded.referenced_author, "original")
        self.assertEqual(
            loaded.referenced_media_urls, ("https://img.test/1.jpg",)
        )
        self.assertEqual(
            loaded.referenced_media_assets[0].playback_url,
            "https://video.test/1.mp4",
        )
        self.assertEqual(loaded.referenced_media_assets[0].alt_text, "cat dancing")
        self.assertEqual(loaded.referenced_created_at, 980)
        self.assertEqual(loaded.referenced_likes, 8)
        self.assertEqual(loaded.referenced_reposts + loaded.referenced_quotes, 3)

    def test_pons_copy_survives_database_reopen_for_source_ca_deduplication(self):
        social = SocialPost(
            post_id="pons-copy:0x1111111111111111111111111111111111111111",
            author="0x2222222222222222222222222222222222222222",
            text="Pons source token Exact Meme ($EXACT)",
            created_at=1_000,
            fetched_at=1_001,
            source_kind="pons",
            source_channel="pons_copy",
            event_type="token_launched",
            token_address="0x1111111111111111111111111111111111111111",
        )
        candidate = Candidate(
            candidate_id="pons-source-ca-once",
            title="Pons copy: Exact Meme",
            terms=("Exact Meme", "EXACT"),
            state="ready",
            reasons=("pons_trusted_deployer",),
            source_posts=(social,),
            first_seen_at=1_001,
            last_seen_at=1_001,
            suggested_name="Exact Meme",
            suggested_symbol="EXACT",
            category="pons_copy",
            auto_action="launch",
            canonical_post_id=social.post_id,
            source_token_address=social.token_address,
        )
        self.store.upsert_posts((social,), DetectionRules())
        self.store.upsert_candidates((candidate,))
        self.store.close()

        self.store = HotspotStore(str(Path(self.temp.name) / "hotspot.db"))

        loaded = self.store.candidate(candidate.candidate_id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["source_token_address"], social.token_address)
        posts = self.store.recent_posts(0, 10)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].source_channel, "pons_copy")

    def test_auto_queue_keeps_multiple_variants_under_one_source(self):
        social = SocialPost(
            post_id="source-1",
            author="vladtenev",
            text="Today we build a head start",
            created_at=990,
            fetched_at=1_000,
            source_channel="priority_account",
        )
        candidate = Candidate(
            candidate_id="b" * 20,
            title=social.text,
            terms=("head", "start"),
            state="ready",
            reasons=("priority_account",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="A Head Start",
            suggested_symbol="HEADSTART",
            auto_action="launch",
            canonical_post_id="source-1",
            variant_plan=(
                {
                    "index": 1,
                    "name": "A Head Start",
                    "symbol": "HEADSTART",
                    "treatment": "literal_fast_path",
                    "image_strategy": "generated_text_card",
                    "delay_seconds": 0,
                },
                {
                    "index": 2,
                    "name": "A Head Start",
                    "symbol": "HEADSTART",
                    "treatment": "same_name_alternate_visual",
                    "image_strategy": "alternate_visual",
                    "delay_seconds": 0,
                },
                {
                    "index": 3,
                    "name": "Early Coin",
                    "symbol": "EARLY",
                    "treatment": "alternate_name_and_visual",
                    "image_strategy": "alternate_name_visual",
                    "delay_seconds": 0,
                    "wallet_position": 3,
                    "wave": 1,
                },
                {
                    "index": 4,
                    "name": "America",
                    "symbol": "AMERICA",
                    "treatment": "second_wave_alternate_visual",
                    "image_strategy": "second_wave_visual_1",
                    "delay_seconds": 120,
                    "wallet_position": 4,
                    "wave": 2,
                },
            ),
        )
        self.store.upsert_candidates([candidate])
        jobs = self.store.enqueue_variants(
            candidate.candidate_id,
            1_010,
            assignments=(
                ("wallet-01", "0x01"),
                ("wallet-02", "0x02"),
                ("wallet-03", "0x03"),
                ("wallet-04", "0x04"),
            ),
            publisher_mode="dry_run",
        )
        self.assertEqual(len(jobs), 4)
        self.assertEqual({job["wallet_slot"] for job in jobs}, {
            "wallet-01", "wallet-02", "wallet-03", "wallet-04"
        })
        self.assertEqual({job["variant_count"] for job in jobs}, {4})
        self.assertEqual(len({job["wallet_slot"] for job in jobs}), 4)
        self.assertEqual([job["wave"] for job in jobs], [1, 1, 1, 2])
        self.assertEqual(
            [job["scheduled_at"] for job in jobs],
            [1_010, 1_010, 1_010, 1_130],
        )
        self.assertEqual(self.store.candidate(candidate.candidate_id)["state"], "queued")

    def test_reopen_purges_obsolete_chain_monitor_records(self):
        chain_post = SocialPost(
            post_id="portal:old",
            author="0xold",
            text="Old portal launch",
            created_at=990,
            fetched_at=1_000,
            source_kind="chain",
            source_channel="portal_launch",
        )
        self.store.upsert_posts([chain_post], DetectionRules())
        candidate = Candidate(
            candidate_id="c" * 20,
            title="Old portal launch",
            terms=("old",),
            state="ready",
            reasons=("portal_launch",),
            source_posts=(chain_post,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Old",
            suggested_symbol="OLD",
        )
        self.store.upsert_candidates([candidate])
        database_path = self.store.path
        self.store.close()
        self.store = HotspotStore(database_path)
        self.assertIsNone(self.store.candidate(candidate.candidate_id))
        self.assertEqual(self.store.recent_posts(0), [])

    def test_rejects_wallet_reuse_within_one_source_meme(self):
        social = SocialPost(
            post_id="unique-wallet-source",
            author="source",
            text="One meme, unique wallets",
            created_at=1_000,
            fetched_at=1_000,
        )
        candidate = Candidate(
            candidate_id="1" * 20,
            title=social.text,
            terms=("unique", "wallets"),
            state="ready",
            reasons=("new_post",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Unique Wallets",
            suggested_symbol="UNIQUE",
            auto_action="launch",
            canonical_post_id=social.post_id,
            variant_plan=(
                {"index": 1, "delay_seconds": 0, "wallet_position": 1},
                {"index": 2, "delay_seconds": 30, "wallet_position": 1},
            ),
        )
        self.store.upsert_candidates([candidate])
        with self.assertRaisesRegex(ValueError, "cannot reuse a wallet position"):
            self.store.enqueue_variants(
                candidate.candidate_id,
                1_010,
                assignments=(("wallet-01", "0x01"),),
                publisher_mode="portal",
            )

    def test_rejects_wallet_reuse_across_jobs_for_the_same_source_post(self):
        social = SocialPost(
            post_id="shared-source",
            author="source",
            text="One source can be processed more than once",
            created_at=1_000,
            fetched_at=1_000,
        )
        first = Candidate(
            candidate_id="2" * 20,
            title=social.text,
            terms=("shared", "source"),
            state="ready",
            reasons=("new_post",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Shared Source",
            suggested_symbol="SHARED",
            auto_action="launch",
            canonical_post_id=social.post_id,
        )
        second = Candidate(
            candidate_id="3" * 20,
            title=social.text,
            terms=("shared", "source"),
            state="ready",
            reasons=("new_post",),
            source_posts=(social,),
            first_seen_at=1_001,
            last_seen_at=1_001,
            suggested_name="Shared Source Again",
            suggested_symbol="SHARED2",
            auto_action="launch",
            canonical_post_id=social.post_id,
        )
        self.store.upsert_candidates([first, second])
        self.store.enqueue_variants(
            first.candidate_id,
            1_010,
            assignments=(("wallet-01", "0x01"),),
            publisher_mode="portal",
        )

        with self.assertRaisesRegex(ValueError, "earlier job"):
            self.store.enqueue_variants(
                second.candidate_id,
                1_020,
                assignments=(("wallet-01", "0x01"),),
                publisher_mode="portal",
            )

    def test_live_job_can_be_claimed_and_completed_once_due(self):
        social = SocialPost(
            post_id="live-source",
            author="source",
            text="A cat called Relay",
            created_at=1_000,
            fetched_at=1_000,
            source_channel="key_account",
        )
        candidate = Candidate(
            candidate_id="d" * 20,
            title=social.text,
            terms=("cat", "relay"),
            state="ready",
            reasons=("key_account",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Relay Cat",
            suggested_symbol="RELAY",
            auto_action="launch",
            canonical_post_id="live-source",
            variant_plan=(
                {
                    "index": 1,
                    "name": "Relay Cat",
                    "symbol": "RELAY",
                    "delay_seconds": 10,
                },
            ),
        )
        self.store.upsert_candidates([candidate])
        self.store.enqueue_variants(
            candidate.candidate_id,
            1_010,
            assignments=(("wallet-01", "0x01"),),
            publisher_mode="portal",
        )
        self.assertIsNone(self.store.claim_due_launch_job(1_019))
        job = self.store.claim_due_launch_job(1_020)
        self.assertIsNotNone(job)
        assert job is not None
        self.assertEqual(job["status"], "preparing")
        proposal = {**job, "tx_hash": "0xabc", "token_address": "0xtoken"}
        self.store.update_launch_job(
            int(job["job_id"]),
            status="broadcasting",
            proposal=proposal,
            now=1_021,
        )
        self.store.complete_launch_job(job, proposal=proposal, now=1_022)
        self.assertEqual(self.store.outbox()[0]["status"], "confirmed")
        self.assertEqual(self.store.candidate(candidate.candidate_id)["state"], "published")

    def test_transient_launch_failure_uses_extended_backoff(self):
        social = SocialPost(
            post_id="retry-source",
            author="source",
            text="A cat called Retry",
            created_at=1_000,
            fetched_at=1_000,
            source_channel="cat_discovery",
        )
        candidate = Candidate(
            candidate_id="e" * 20,
            title=social.text,
            terms=("cat", "retry"),
            state="ready",
            reasons=("cat_fast_lane",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Retry Cat",
            suggested_symbol="RETRYCAT",
            auto_action="launch",
            canonical_post_id="retry-source",
        )
        self.store.upsert_candidates([candidate])
        self.store.enqueue_variants(
            candidate.candidate_id,
            1_010,
            assignments=(("wallet-01", "0x01"),),
            publisher_mode="portal",
        )

        due_at = 1_010
        for delay in (5, 15, 45, 120, 300):
            job = self.store.claim_due_launch_job(due_at)
            self.assertIsNotNone(job)
            assert job is not None
            retried_at = due_at + 1
            self.assertEqual(
                self.store.retry_or_fail_launch_job(
                    job,
                    now=retried_at,
                    error="eth_estimateGas failed: execution reverted",
                ),
                "queued",
            )
            self.assertIsNone(
                self.store.claim_due_launch_job(retried_at + delay - 1)
            )
            due_at = retried_at + delay

        job = self.store.claim_due_launch_job(due_at)
        self.assertIsNotNone(job)
        assert job is not None
        self.assertEqual(
            self.store.retry_or_fail_launch_job(
                job,
                now=due_at + 1,
                error="still reverting",
            ),
            "failed",
        )
        self.assertEqual(self.store.outbox()[0]["status"], "failed")

    def test_cancels_long_delay_tail_and_completes_candidate(self):
        social = SocialPost(
            post_id="long-tail-source",
            author="source",
            text="A short-lived meme",
            created_at=1_000,
            fetched_at=1_000,
            source_channel="narrative_scout",
        )
        candidate = Candidate(
            candidate_id="f" * 20,
            title=social.text,
            terms=("short", "meme"),
            state="ready",
            reasons=("narrative_scout",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Short Meme",
            suggested_symbol="SHORT",
            auto_action="launch",
            canonical_post_id="long-tail-source",
            variant_plan=(
                {"index": 1, "name": "Short Meme", "symbol": "SHORT", "delay_seconds": 0},
                {"index": 2, "name": "Short Meme", "symbol": "SHORT", "delay_seconds": 1_500},
            ),
        )
        self.store.upsert_candidates([candidate])
        self.store.enqueue_variants(
            candidate.candidate_id,
            1_010,
            assignments=(("wallet-01", "0x01"), ("wallet-02", "0x02")),
            publisher_mode="portal",
        )
        job = self.store.claim_due_launch_job(1_010)
        self.assertIsNotNone(job)
        assert job is not None
        proposal = {**job, "tx_hash": "0xabc", "token_address": "0xtoken"}
        self.store.complete_launch_job(job, proposal=proposal, now=1_011)
        self.assertEqual(self.store.candidate(candidate.candidate_id)["state"], "queued")

        cancelled = self.store.cancel_queued_launch_jobs(
            min_delay_seconds=1_000,
            now=1_012,
            reason="long-tail delays are disabled",
        )
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0]["delay_seconds"], 1_500)
        self.assertEqual(
            [item["status"] for item in self.store.outbox()],
            ["confirmed", "cancelled"],
        )
        self.assertEqual(
            self.store.candidate(candidate.candidate_id)["state"], "published"
        )

    def test_stale_queue_is_cancelled_before_it_can_resume(self):
        social = SocialPost(
            post_id="stale-source",
            author="source",
            text="A stale meme",
            created_at=1_000,
            fetched_at=1_000,
        )
        candidate = Candidate(
            candidate_id="stale-candidate",
            title=social.text,
            terms=("stale",),
            state="ready",
            reasons=("new_post",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Stale Meme",
            suggested_symbol="STALE",
            auto_action="launch",
        )
        self.store.upsert_candidates([candidate])
        self.store.enqueue_variants(
            candidate.candidate_id,
            1_001,
            assignments=(("wallet-01", "0x01"),),
            publisher_mode="portal",
        )

        changed = self.store.cancel_stale_launch_jobs(
            before=1_100,
            now=1_200,
            reason="queue expired",
        )

        self.assertEqual(changed, 1)
        self.assertIsNone(self.store.claim_due_launch_job(1_200))
        self.assertEqual(self.store.outbox()[0]["status"], "cancelled")
        self.assertEqual(
            self.store.candidate(candidate.candidate_id)["state"], "rejected"
        )

    def test_failed_heat_gate_cancels_current_and_later_versions(self):
        social = SocialPost(
            post_id="heat-source",
            author="source",
            text="A meme called Heat",
            created_at=1_000,
            fetched_at=1_000,
            source_channel="meme_discovery",
        )
        candidate = Candidate(
            candidate_id="9" * 20,
            title=social.text,
            terms=("heat",),
            state="ready",
            reasons=("meme_discovery",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Heat",
            suggested_symbol="HEAT",
            auto_action="launch",
            canonical_post_id="heat-source",
            variant_plan=(
                {"index": 1, "delay_seconds": 0, "wallet_position": 1},
                {
                    "index": 2,
                    "delay_seconds": 25,
                    "wallet_position": 2,
                    "heat_gate": "early",
                },
                {
                    "index": 3,
                    "delay_seconds": 90,
                    "wallet_position": 3,
                    "heat_gate": "sustained",
                },
            ),
        )
        self.store.upsert_candidates([candidate])
        self.store.enqueue_variants(
            candidate.candidate_id,
            1_010,
            assignments=(
                ("wallet-01", "0x01"),
                ("wallet-02", "0x02"),
                ("wallet-03", "0x03"),
            ),
            publisher_mode="portal",
        )
        first = self.store.claim_due_launch_job(1_010)
        assert first is not None
        self.store.complete_launch_job(first, proposal=first, now=1_011)
        second = self.store.claim_due_launch_job(1_035)
        assert second is not None

        changed = self.store.cancel_launch_jobs_from(
            candidate.candidate_id,
            2,
            now=1_036,
            reason="early_heat_insufficient",
        )

        self.assertEqual(changed, 2)
        self.assertEqual(
            [item["status"] for item in self.store.outbox()],
            ["confirmed", "cancelled", "cancelled"],
        )
        self.assertEqual(
            self.store.candidate(candidate.candidate_id)["state"], "published"
        )

    def test_new_first_variant_is_claimed_before_an_older_followup(self):
        first_post = SocialPost(
            post_id="source-old",
            author="source",
            text="Old source",
            created_at=1_000,
            fetched_at=1_000,
        )
        old_candidate = Candidate(
            candidate_id="a" * 20,
            title="Old source",
            terms=("old",),
            state="ready",
            reasons=("new_post",),
            source_posts=(first_post,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Old Source",
            suggested_symbol="OLD",
            auto_action="launch",
            variant_plan=(
                {"index": 1, "delay_seconds": 0, "wallet_position": 1},
                {"index": 2, "delay_seconds": 0, "wallet_position": 2},
            ),
        )
        self.store.upsert_candidates([old_candidate])
        self.store.enqueue_variants(
            old_candidate.candidate_id,
            1_001,
            assignments=(("wallet-01", "0x01"), ("wallet-02", "0x02")),
            publisher_mode="portal",
        )
        first_job = self.store.claim_due_launch_job(1_001)
        assert first_job is not None
        self.store.complete_launch_job(first_job, proposal=first_job, now=1_002)

        new_post = SocialPost(
            post_id="source-new",
            author="source",
            text="New source",
            created_at=1_002,
            fetched_at=1_002,
        )
        new_candidate = Candidate(
            candidate_id="b" * 20,
            title="New source",
            terms=("new",),
            state="ready",
            reasons=("new_post",),
            source_posts=(new_post,),
            first_seen_at=1_002,
            last_seen_at=1_002,
            suggested_name="New Source",
            suggested_symbol="NEW",
            auto_action="launch",
            variant_plan=(
                {"index": 1, "delay_seconds": 0, "wallet_position": 1},
            ),
        )
        self.store.upsert_candidates([new_candidate])
        self.store.enqueue_variants(
            new_candidate.candidate_id,
            1_003,
            assignments=(("wallet-03", "0x03"),),
            publisher_mode="portal",
        )

        claimed = self.store.claim_due_launch_job(1_003)
        assert claimed is not None
        self.assertEqual(claimed["candidate_id"], new_candidate.candidate_id)
        self.assertEqual(claimed["variant_index"], 1)

    def test_terminal_candidate_keeps_original_launch_material_on_reingest(self):
        social = post(0, 1_000)
        launched = Candidate(
            candidate_id="terminal-material",
            title="Original",
            terms=("original",),
            state="ready",
            reasons=("meme_discovery",),
            source_posts=(social,),
            first_seen_at=1_000,
            last_seen_at=1_000,
            suggested_name="Original Meme",
            suggested_symbol="ORIGINAL",
            auto_action="launch",
        )
        self.store.upsert_candidates([launched])
        self.store.enqueue(
            launched.candidate_id,
            1_001,
            wallet_slot="wallet-01",
            wallet_address="0x01",
            publisher_mode="portal",
        )
        changed = Candidate(
            **{
                **launched.__dict__,
                "state": "ignored",
                "last_seen_at": 1_020,
                "suggested_name": "Wrong Reparse",
                "auto_action": "skip",
                "skip_reason": "no_concrete_meme_object",
            }
        )
        self.store.upsert_candidates([changed])

        stored = self.store.candidate(launched.candidate_id)
        assert stored is not None
        self.assertEqual(stored["state"], "queued")
        self.assertEqual(stored["suggested_name"], "Original Meme")
        self.assertEqual(stored["auto_action"], "launch")

    def test_candidate_feed_can_hide_old_history_without_deleting_it(self):
        old = Candidate(
            candidate_id="old-feed-item",
            title="Old",
            terms=("old",),
            state="ready",
            reasons=("new_post",),
            source_posts=(post(0, 100),),
            first_seen_at=100,
            last_seen_at=100,
            suggested_name="Old",
            suggested_symbol="OLD",
        )
        self.store.upsert_candidates([old])
        self.assertEqual(self.store.candidates(since=101), [])
        self.assertIsNotNone(self.store.candidate(old.candidate_id))


if __name__ == "__main__":
    unittest.main()
