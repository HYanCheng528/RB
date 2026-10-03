from __future__ import annotations

import unittest

from hotspot_radar.material import MaterialProcessor
from hotspot_radar.models import MediaAsset, SocialPost


def post(text: str, *, channel: str = "discovery", **values) -> SocialPost:
    return SocialPost(
        post_id=str(values.pop("post_id", "1")),
        author=str(values.pop("author", "source")),
        text=text,
        created_at=1,
        fetched_at=1,
        source_channel=channel,
        **values,
    )


class StubCatDetector:
    def __init__(self, result: bool) -> None:
        self.result = result
        self.urls: list[str] = []

    def detects_cat(self, preview_url: str) -> bool:
        self.urls.append(preview_url)
        return self.result


class MaterialProcessorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.processor = MaterialProcessor()

    def test_cat_backbone_post_becomes_concrete_material(self):
        result = self.processor.process(
            post(
                "cat videos are really the backbone of the internet",
                channel="key_account",
                author="YouTube",
            )
        )
        self.assertEqual(result.action, "launch")
        self.assertEqual((result.name, result.symbol), ("Internet Backbone Cat", "BACKBONE"))

    def test_explicit_catinme_phrase_is_preserved(self):
        result = self.processor.process(
            post("ngl catinme is a great meme", channel="narrative_scout")
        )
        self.assertEqual((result.name, result.symbol), ("catinme", "CATINME"))

    def test_priority_build_phrase_is_extracted_without_meme_word(self):
        result = self.processor.process(
            post(
                "Most companies build products. Today we build a head start for American children.",
                channel="priority_account",
                author="vladtenev",
            )
        )
        self.assertEqual((result.name, result.symbol), ("A Head Start", "HEADSTART"))

    def test_black_cat_name_does_not_include_leading_preposition(self):
        result = self.processor.process(
            post(
                "Haze is back. Will do this legit for the black cat on Robinhood.",
                channel="narrative_scout",
            )
        )
        self.assertEqual((result.name, result.symbol), ("The Black Cat", "HAZE"))

    def test_contract_does_not_block_concrete_cat_material(self):
        result = self.processor.process(
            post("cat meme 0x1111111111111111111111111111111111111111")
        )
        self.assertEqual((result.action, result.category), ("launch", "cat"))

    def test_bankr_reference_media_is_not_mistaken_for_a_new_request(self):
        result = self.processor.process(
            post(
                "@Bradenization @bankrbot Just that.",
                channel="bankr_reference_noise",
                referenced_text="Bankr can launch memecoins and build an app.",
                referenced_media_urls=("https://img.test/old.jpg",),
            )
        )
        self.assertEqual(result.action, "skip")
        self.assertEqual(
            result.skip_reason,
            "bankr_not_media_request_or_named_ca_reply",
        )

    def test_current_bankr_launch_command_is_source_material(self):
        result = self.processor.process(
            post(
                "Hey @bankrbot launch $ALIEN on robinhood chain",
                channel="bankr_command",
                media_urls=("https://img.test/alien.jpg",),
            )
        )
        self.assertEqual((result.action, result.name, result.symbol), ("launch", "ALIEN", "ALIEN"))
        self.assertEqual(result.trigger, "bankr_media_request")

    def test_bankr_request_without_attached_media_is_ignored(self):
        result = self.processor.process(
            post(
                "@bankrbot create token Hoodlana $HOODLANA on robinhood chain",
                channel="bankr_command",
            )
        )
        self.assertEqual(result.action, "skip")

    def test_bankr_transfer_command_is_noise(self):
        result = self.processor.process(
            post(
                "@bankrbot send 0.1 ETH to 0x1111111111111111111111111111111111111111",
                channel="bankr_command",
            )
        )
        self.assertEqual(result.action, "skip")

    def test_bankr_failed_deployment_reply_is_noise(self):
        result = self.processor.process(
            post(
                "I attempted to deploy $FAIL but the transaction failed",
                channel="bankr_command",
                author="bankrbot",
                event_type="reply",
            )
        )
        self.assertEqual(result.action, "skip")

    def test_bankr_command_still_requires_its_own_media(self):
        result = self.processor.process(
            post(
                "@bankrbot launch $WRONG on robinhood chain; reply with the corrected answer",
                channel="bankr_command",
            )
        )
        self.assertEqual(result.action, "skip")

    def test_bankr_media_request_needs_no_chain_or_action_word(self):
        result = self.processor.process(
            post(
                "Hey @bankrbot $MSGA this one",
                channel="bankr_command",
                media_urls=("https://img.test/msga.jpg",),
            )
        )
        self.assertEqual(
            (result.action, result.name, result.symbol, result.trigger),
            ("launch", "MSGA", "MSGA", "bankr_media_request"),
        )
        self.assertEqual(result.selected_image_url, "https://img.test/msga.jpg")

    def test_bankr_reply_with_name_and_evm_ca_is_a_text_card(self):
        result = self.processor.process(
            post(
                "@requester deployed Harvest Fruit contract address is "
                "0x1111111111111111111111111111111111111111",
                channel="bankr_reply",
                author="bankrbot",
                event_type="reply",
                is_reply=True,
                referenced_media_urls=("https://img.test/original.jpg",),
            )
        )
        self.assertEqual(
            (result.action, result.name, result.symbol, result.trigger),
            ("launch", "Harvest Fruit", "HF", "bankr_ca_reply"),
        )
        self.assertEqual(result.image_strategy, "bankr_reply_text_card")
        self.assertEqual(result.selected_image_url, "")
        self.assertEqual(
            result.token_address,
            "0x1111111111111111111111111111111111111111",
        )

    def test_bankr_reply_does_not_require_a_deploy_verb_or_evm_chain(self):
        result = self.processor.process(
            post(
                "@requester Token: Moon Cat\nCA: "
                "7YWHMfk9JZeALMcGJ9h8mS6QPCk8dM9QkAqT7aYp",
                channel="bankr_reply",
                author="bankrbot",
                event_type="reply",
                is_reply=True,
            )
        )
        self.assertEqual(
            (result.action, result.name, result.symbol, result.trigger),
            ("launch", "Moon Cat", "MOONCAT", "bankr_ca_reply"),
        )

    def test_bankr_reply_with_ca_but_no_coin_name_is_ignored(self):
        result = self.processor.process(
            post(
                "@requester contract address is "
                "0x1111111111111111111111111111111111111111",
                channel="bankr_reply",
                author="bankrbot",
                event_type="reply",
                is_reply=True,
            )
        )
        self.assertEqual(result.action, "skip")

    def test_bankr_multiline_reply_prefers_token_name_and_parenthesized_ticker(self):
        result = self.processor.process(
            post(
                "deployed. here's the rundown:\n\n"
                "token: triton (TRITON)\n"
                "chain: robinhood\n"
                "contract: 0x1111111111111111111111111111111111111111\n"
                "supply: 100B",
                channel="bankr_reply",
                author="bankrbot",
                event_type="reply",
                is_reply=True,
            )
        )
        self.assertEqual(
            (result.name, result.symbol),
            ("Triton", "TRITON"),
        )

    def test_bankr_multiline_reply_preserves_mixed_case_token_name(self):
        result = self.processor.process(
            post(
                "HoodJak is live.\n\n"
                "- Token: HoodJak (HoodJack)\n"
                "- Contract: 0x1111111111111111111111111111111111111111",
                channel="bankr_reply",
                author="bankrbot",
                event_type="reply",
                is_reply=True,
            )
        )
        self.assertEqual(
            (result.name, result.symbol),
            ("HoodJak", "HOODJACK"),
        )

    def test_bankr_long_reply_extracts_name_from_launched_name_ca_phrase(self):
        result = self.processor.process(
            post(
                "to get someone to review your ecosystem, provide direct links.\n\n"
                "since you launched MfT "
                "(0x1111111111111111111111111111111111111111) on base, "
                "you can point them to the pool and dashboards.",
                channel="bankr_reply",
                author="bankrbot",
                event_type="reply",
                is_reply=True,
            )
        )
        self.assertEqual((result.name, result.symbol), ("MfT", "MFT"))

    def test_noncat_discovery_without_a_concrete_meme_is_ignored(self):
        result = self.processor.process(post("Tiny penguin visits the trading floor"))
        self.assertEqual(result.skip_reason, "no_concrete_meme_object")

    def test_named_general_meme_with_media_is_launchable(self):
        result = self.processor.process(
            post(
                "A new meme called Dancing Banana is going viral",
                channel="meme_discovery",
                media_urls=("https://img.test/banana.jpg",),
            )
        )
        self.assertEqual((result.name, result.symbol), ("Dancing Banana", "DB"))

    def test_quoted_named_dog_is_extracted(self):
        result = self.processor.process(
            post(
                'This viral DOG named "CUCU" literally looks like Cucurella',
                channel="meme_discovery",
                media_urls=("https://img.test/cucu.jpg",),
            )
        )
        self.assertEqual((result.name, result.symbol), ("CUCU", "CUCU"))

    def test_meme_character_sentence_is_extracted(self):
        result = self.processor.process(
            post(
                "Sage Man is a meme-character born on 4chan with deep lore",
                channel="meme_discovery",
                media_urls=("https://img.test/sage.jpg",),
            )
        )
        self.assertEqual((result.name, result.symbol), ("Sage Man", "SAGEMAN"))

    def test_reaction_video_caption_derives_subject_name(self):
        result = self.processor.process(
            post(
                "zach campbell sped up dancing happy reaction video clip meme",
                channel="meme_discovery",
                media_urls=("https://img.test/reaction.jpg",),
            )
        )
        self.assertEqual(result.name, "Zach Campbell")

    def test_messy_english_reaction_caption_is_not_blocked_by_naming(self):
        result = self.processor.process(
            post(
                "whitexican freestyle rap song idk the name but he looks dumb reaction video meme stan twitter",
                channel="meme_discovery",
                media_urls=("https://img.test/reaction.jpg",),
            )
        )
        self.assertEqual(result.action, "launch")
        self.assertEqual(result.name, "Whitexican Freestyle Rap Song")

    def test_key_account_short_media_caption_is_launchable(self):
        result = self.processor.process(
            post(
                "Ancient times",
                channel="key_account",
                author="elonmusk",
                media_urls=("https://img.test/ancient.jpg",),
            )
        )
        self.assertEqual((result.name, result.symbol), ("Ancient Times", "AT"))

    def test_editorial_account_short_headline_is_material(self):
        processor = MaterialProcessor(editorial_accounts=("Forbes",))
        result = processor.process(
            post(
                "FIFA Not U.S. Economy Is Big World Cup Winner So Far",
                channel="key_account",
                author="Forbes",
                media_urls=("https://img.test/article.jpg",),
            )
        )
        self.assertEqual(result.action, "launch")

    def test_editorial_account_explicit_meme_still_passes(self):
        processor = MaterialProcessor(editorial_accounts=("Forbes",))
        result = processor.process(
            post(
                "A new reaction meme called Office Banana is going viral",
                channel="key_account",
                author="Forbes",
                media_urls=("https://img.test/banana.jpg",),
            )
        )
        self.assertEqual((result.action, result.name), ("launch", "Office Banana"))

    def test_key_account_news_caption_with_media_is_material(self):
        result = self.processor.process(
            post(
                "Federal Reserve policymakers told the committee that inflation remains high",
                channel="key_account",
                media_urls=("https://img.test/news.jpg",),
            )
        )
        self.assertEqual(result.action, "launch")

    def test_generic_one_word_quote_stays_ignored(self):
        result = self.processor.process(
            post("True", channel="key_account", media_urls=("https://img.test/quote.jpg",))
        )
        self.assertEqual(result.skip_reason, "no_concrete_meme_object")

    def test_direct_reply_does_not_use_caption_fallback(self):
        result = self.processor.process(
            post(
                "image has a robinhood logo",
                channel="narrative_scout",
                event_type="reply",
                media_urls=("https://img.test/reply.jpg",),
            )
        )
        self.assertEqual(result.skip_reason, "no_concrete_meme_object")

    def test_narrative_quote_prefers_outer_meme_caption(self):
        result = self.processor.process(
            post(
                "spongebob birthday\n\nlets run a chill meme",
                channel="narrative_scout",
                event_type="quote",
                referenced_text="Happy 40th Birthday to SpongeBob",
                referenced_media_urls=("https://img.test/spongebob.jpg",),
            )
        )
        self.assertEqual(result.name, "Spongebob Birthday")

    def test_long_launchpad_promotion_is_not_caption_material(self):
        result = self.processor.process(
            post(
                "everyone is obsessed with memecoins but this platform and its token will launch after an airdrop",
                channel="narrative_scout",
                event_type="quote",
                media_urls=("https://img.test/platform.jpg",),
            )
        )
        self.assertEqual(result.action, "skip")

    def test_launchpad_product_announcement_is_not_meme_material(self):
        result = self.processor.process(
            post(
                "AgentOS is live, an open microkernel agent runtime with persistent local memory",
                channel="ecosystem",
                author="bankrbot",
                media_urls=("https://img.test/agentos.jpg",),
            )
        )
        self.assertEqual(result.skip_reason, "product_or_program_noise")

    def test_launchpad_explicit_meme_is_material(self):
        result = self.processor.process(
            post(
                "Meet Hood Banana, our new meme mascot",
                channel="ecosystem",
                author="flapdotsh",
                media_urls=("https://img.test/banana.jpg",),
            )
        )
        self.assertEqual((result.action, result.name), ("launch", "Hood Banana"))

    def test_long_operational_post_with_incidental_cat_word_is_ignored(self):
        result = self.processor.process(
            post(
                "The new interface is up and lets users browse historical launches. "
                "We considered token spam for a long time. People loved the cat, but "
                "new launches remain disabled while the infrastructure is rebuilt.",
                channel="priority_account",
                author="noxa_fi",
            )
        )
        self.assertEqual(result.skip_reason, "no_concrete_meme_object")

    def test_non_generic_cashtag_can_name_concrete_direct_media(self):
        result = self.processor.process(
            post(
                "what does $CASHCAT have to do with noxa quitting?",
                channel="narrative_scout",
                media_urls=("https://img.test/cashcat.jpg",),
            )
        )
        self.assertEqual((result.action, result.name, result.symbol), ("launch", "CASHCAT", "CASHCAT"))

    def test_discovery_ticker_with_media_is_not_blocked_as_existing_token(self):
        result = self.processor.process(
            post(
                "$PCAT market update",
                channel="cat_discovery",
                media_urls=("https://img.test/pcat.jpg",),
            )
        )
        self.assertEqual((result.action, result.name, result.symbol), ("launch", "PCAT", "PCAT"))

    def test_direct_ticker_meme_without_media_can_use_a_text_card(self):
        result = self.processor.process(
            post(
                "Trench needs its own cult coin. Better incentives create better memes. $TRENCHER",
                channel="narrative_scout",
            )
        )
        self.assertEqual((result.action, result.name, result.symbol), ("launch", "TRENCHER", "TRENCHER"))

    def test_named_news_story_can_become_material(self):
        result = self.processor.process(
            post(
                "A massive data center project called Stratos is taking over the timeline",
                channel="narrative_scout",
                media_urls=("https://img.test/stratos.jpg",),
            )
        )
        self.assertEqual((result.action, result.name, result.symbol), ("launch", "Stratos", "STRATOS"))

    def test_discovery_quote_uses_root_material_not_outer_promotion(self):
        result = self.processor.process(
            post(
                "This old token has huge meme potential called Wrong Coin",
                channel="meme_discovery",
                event_type="quote",
                referenced_text="A new meme called Dancing Banana is going viral",
                referenced_media_urls=("https://img.test/banana.jpg",),
            )
        )
        self.assertEqual((result.name, result.symbol), ("Dancing Banana", "DB"))

    def test_watched_quote_can_name_the_root_visual(self):
        result = self.processor.process(
            post(
                "This should be called Hood Banana",
                channel="key_account",
                event_type="quote",
                referenced_text="look at this reaction image",
                referenced_media_urls=("https://img.test/banana.jpg",),
            )
        )
        self.assertEqual(result.name, "Hood Banana")

    def test_called_pronoun_in_news_is_not_treated_as_a_token_name(self):
        result = self.processor.process(
            post('When asked if he had called 911, he replied, "No, that is why I called you."', channel="key_account")
        )
        self.assertEqual(result.action, "skip")

    def test_possessive_cat_phrase_uses_generic_cat_name(self):
        result = self.processor.process(
            post(
                "hello mutuals here is my cat holding her feet",
                channel="narrative_scout",
                media_urls=("https://img.test/cat.jpg",),
            )
        )
        self.assertEqual((result.name, result.symbol), ("Internet Cat", "IC"))

    def test_x_alt_text_can_identify_a_cat_without_caption_keyword(self):
        result = self.processor.process(
            post(
                "look at him",
                channel="narrative_scout",
                media_assets=(
                    MediaAsset("photo", "https://img.test/cat.jpg", alt_text="an orange cat on a chair"),
                ),
            )
        )
        self.assertEqual((result.action, result.category), ("launch", "cat"))

    def test_local_visual_fallback_can_promote_an_image_only_cat(self):
        detector = StubCatDetector(True)
        processor = MaterialProcessor(cat_detector=detector)
        result = processor.process(
            post(
                "look at this",
                channel="narrative_scout",
                media_urls=("https://pbs.twimg.com/media/cat.jpg",),
            )
        )
        self.assertEqual((result.action, result.category), ("launch", "cat"))
        self.assertEqual(detector.urls, ["https://pbs.twimg.com/media/cat.jpg"])

    def test_plain_viral_news_is_not_treated_as_a_meme(self):
        result = self.processor.process(
            post(
                "First make a viral claim about fuel and delete it when called out",
                channel="meme_discovery",
                media_urls=("https://img.test/news.jpg",),
            )
        )
        self.assertEqual(result.action, "skip")

    def test_structured_x_video_is_preserved_for_dynamic_upload(self):
        result = self.processor.process(
            post(
                "teacher dancing reaction video meme",
                channel="meme_discovery",
                media_assets=(
                    MediaAsset(
                        "video",
                        "https://pbs.twimg.com/media/preview.jpg",
                        playback_url="https://video.twimg.com/video.mp4",
                    ),
                ),
            )
        )
        self.assertEqual(result.image_strategy, "source_animation")
        self.assertEqual(result.selected_media_type, "video")
        self.assertEqual(result.selected_media_url, "https://video.twimg.com/video.mp4")


if __name__ == "__main__":
    unittest.main()
