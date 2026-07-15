from hotspot_radar.config import DetectionRules
from hotspot_radar.detector import HotspotDetector
from hotspot_radar.material import MaterialProcessor
from hotspot_radar.models import SocialPost


def post(**overrides):
    values = {
        "post_id": "101",
        "author": "alpha_source",
        "text": "Meet Pixel Frog, our new meme character",
        "created_at": 1_000,
        "fetched_at": 1_001,
        "media_urls": ("https://media.example/pixel.png",),
        "source_channel": "priority",
    }
    values.update(overrides)
    return SocialPost(**values)


def test_material_uses_source_media_and_explicit_name():
    decision = MaterialProcessor().process(post())

    assert decision.action == "launch"
    assert decision.category == "animal"
    assert decision.name == "Pixel Frog"
    assert decision.symbol == "PIXELFROG"
    assert decision.selected_image_url.endswith("pixel.png")


def test_discovery_rule_needs_a_launchable_subject():
    decision = MaterialProcessor().process(
        post(
            text="ordinary status update",
            media_urls=(),
            source_channel="discovery_query",
        )
    )

    assert decision.action == "skip"
    assert decision.skip_reason == "no_launchable_subject"


def test_detector_builds_configured_number_of_distinct_wallet_positions():
    rules = DetectionRules(variants_per_post=3, variant_interval_seconds=12)
    candidate = HotspotDetector(rules, ("alpha_source",)).detect((post(),), (), 1_010)[
        0
    ]

    assert candidate.state == "ready"
    assert [item["wallet_position"] for item in candidate.variant_plan] == [1, 2, 3]
    assert [item["delay_seconds"] for item in candidate.variant_plan] == [0, 12, 24]
