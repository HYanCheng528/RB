import json

from hotspot_radar.config import load_hotspot_settings


def test_sources_are_user_configured_and_not_returned_by_status(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "priority_accounts": ["alpha_source"],
                "monitored_accounts": ["beta_source"],
                "discovery_queries": ["sample has:images"],
            }
        ),
        encoding="utf-8",
    )

    settings = load_hotspot_settings(path)

    assert len(settings.x_stream_rule_specs()) == 3
    status = json.dumps(settings.public_dict())
    assert "alpha_source" not in status
    assert "beta_source" not in status
    assert "sample has:images" not in status


def test_default_source_lists_are_empty(tmp_path):
    settings = load_hotspot_settings(tmp_path / "missing.json")

    assert settings.x_stream_rule_specs() == ()
    assert settings.account_channels() == {}
