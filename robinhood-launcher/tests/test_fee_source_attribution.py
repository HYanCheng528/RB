from analyze_reference_creator_fees import _source_attribution
from hotspot_radar.config import HotspotSettings


def _detail(**extra):
    value = {
        "reference": {"timestamp": 200},
        "source_post_id": "",
        "source_author": "",
        "source_url": "",
    }
    value.update(extra)
    return value


def test_metadata_x_profile_is_not_reported_as_a_post():
    result = _source_attribution(
        _detail(),
        {"metadata_ok": True},
        None,
        HotspotSettings(),
        {"twitter": "https://x.com/spinor_", "image": "bafy-image"},
    )

    assert result["source_channel"] == "x_profile"
    assert result["source_author"] == "spinor_"
    assert result["source_url"] == "https://x.com/spinor_"
    assert result["origin_platforms"] == ["X 项目主页"]


def test_unresolved_x_status_and_project_website_are_distinct():
    status = _source_attribution(
        _detail(),
        {"metadata_ok": True},
        None,
        HotspotSettings(),
        {"twitter": "https://x.com/example/status/123"},
    )
    website = _source_attribution(
        _detail(),
        {"metadata_ok": True},
        None,
        HotspotSettings(),
        {"website": "https://example.com/meme"},
    )

    assert status["source_channel"] == "x_status_unresolved"
    assert status["source_author"] == "example"
    assert website["source_channel"] == "project_website"
    assert website["origin_platforms"] == ["example.com"]


def test_recent_external_portal_launch_stays_the_primary_source():
    prior = {
        "timestamp": 190,
        "token": "0x1234",
        "is_reference_cluster": False,
    }
    result = _source_attribution(
        _detail(prior_same_name=prior),
        {"metadata_ok": True},
        None,
        HotspotSettings(),
        {"twitter": "https://x.com/example"},
    )

    assert result["source_channel"] == "portal_prior_token"
    assert result["chain_prior_seconds"] == 10
    assert result["source_url"].endswith("/token/0x1234")
    assert result["origin_platforms"] == ["Portal 先发同名币", "X 项目主页"]
