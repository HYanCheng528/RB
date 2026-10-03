from hotspot_radar.xstream import source_channel_for


def test_account_mapping_takes_priority_over_query_tag():
    channel = source_channel_for(
        "alpha_source",
        "post text",
        (),
        ("rb-launcher:discovery_query:0",),
        {"alpha_source": "priority"},
    )

    assert channel == "priority"


def test_query_tag_is_classified_without_named_source_logic():
    channel = source_channel_for(
        "unknown_source",
        "post text",
        (),
        ("rb-launcher:discovery_query:0",),
        {},
    )

    assert channel == "discovery_query"
