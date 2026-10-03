from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hotspot_radar.config import (
    ROBINHOOD_SEQUENCER_FEED_WS_URL,
    ROBINHOOD_SEQUENCER_SUBMIT_URL,
    ROBINHOOD_USDG_ADDRESS,
    ROBINHOOD_WETH_ADDRESS,
    SNIPER_LIVE_CONFIRMATION_PHRASE,
    UNISWAP_PERMIT2_ADDRESS,
    UNISWAP_UNIVERSAL_ROUTER_2_1_1_ADDRESS,
    UNISWAP_V2_FACTORY_ADDRESS,
    UNISWAP_V2_ROUTER02_ADDRESS,
    UNISWAP_V3_FACTORY_ADDRESS,
    UNISWAP_V3_QUOTER_V2_ADDRESS,
    UNISWAP_V3_SWAP_ROUTER02_ADDRESS,
    UNISWAP_V4_POOL_MANAGER_ADDRESS,
    UNISWAP_V4_QUOTER_ADDRESS,
    UNISWAP_V4_STATE_VIEW_ADDRESS,
    HotspotSettings,
    load_hotspot_settings,
)


class HotspotConfigTests(unittest.TestCase):
    def test_initial_buy_matches_reference_wallet_default(self):
        settings = load_hotspot_settings()
        self.assertEqual(settings.initial_quote_wei, 1_000_000_000_000)
        self.assertEqual(settings.launch_tax_rate_bps, 1_000)
        self.assertEqual(settings.publisher_workers, 3)
        self.assertTrue(settings.pons_copy_enabled)
        self.assertEqual(
            settings.pons_initial_buy_threshold_wei,
            500_000_000_000_000_000,
        )
        self.assertEqual(len(settings.pons_trusted_deployers), 5)

    def test_sniper_defaults_are_safe_and_use_official_contracts(self):
        settings = load_hotspot_settings()

        self.assertEqual(settings.sniper_accounts, ("Lennart_up", "mmdotgg"))
        self.assertEqual(settings.sniper_wallet_slot, "wallet-01")
        self.assertEqual(settings.sniper_amount_in_wei, 0)
        self.assertEqual(settings.sniper_min_amount_out_wei, 1)
        self.assertEqual(settings.sniper_session_spend_limit_wei, 0)
        self.assertEqual(settings.sniper_amount_in_raw, 0)
        self.assertEqual(settings.sniper_min_amount_out_raw, 1)
        self.assertEqual(settings.sniper_session_spend_limit_raw, 0)
        self.assertEqual(settings.sniper_quote_token_symbol, "USDG")
        self.assertEqual(settings.sniper_quote_token_decimals, 6)
        self.assertEqual(settings.sniper_submit_url, ROBINHOOD_SEQUENCER_SUBMIT_URL)
        self.assertEqual(settings.sniper_feed_ws_url, ROBINHOOD_SEQUENCER_FEED_WS_URL)
        self.assertEqual(settings.sniper_weth_address, ROBINHOOD_WETH_ADDRESS)
        self.assertEqual(settings.sniper_usdg_address, ROBINHOOD_USDG_ADDRESS)
        self.assertEqual(
            settings.sniper_uniswap_v2_factory_address,
            UNISWAP_V2_FACTORY_ADDRESS,
        )
        self.assertEqual(
            settings.sniper_uniswap_v2_router02_address,
            UNISWAP_V2_ROUTER02_ADDRESS,
        )
        self.assertEqual(
            settings.sniper_uniswap_v3_factory_address,
            UNISWAP_V3_FACTORY_ADDRESS,
        )
        self.assertEqual(
            settings.sniper_uniswap_v3_quoter_v2_address,
            UNISWAP_V3_QUOTER_V2_ADDRESS,
        )
        self.assertEqual(
            settings.sniper_uniswap_v3_swap_router02_address,
            UNISWAP_V3_SWAP_ROUTER02_ADDRESS,
        )
        self.assertEqual(
            settings.sniper_uniswap_v4_pool_manager_address,
            UNISWAP_V4_POOL_MANAGER_ADDRESS,
        )
        self.assertEqual(
            settings.sniper_uniswap_v4_quoter_address,
            UNISWAP_V4_QUOTER_ADDRESS,
        )
        self.assertEqual(
            settings.sniper_uniswap_v4_state_view_address,
            UNISWAP_V4_STATE_VIEW_ADDRESS,
        )
        self.assertEqual(
            settings.sniper_universal_router_address,
            UNISWAP_UNIVERSAL_ROUTER_2_1_1_ADDRESS,
        )
        self.assertEqual(settings.sniper_permit2_address, UNISWAP_PERMIT2_ADDRESS)

    def test_sniper_accounts_have_a_dedicated_official_x_rule(self):
        settings = HotspotSettings(
            sniper_accounts=("Lennart_up", "mmdotgg"),
            fast_accounts=(),
            watch_accounts=(),
            narrative_accounts=(),
            meme_accounts=(),
            ecosystem_accounts=(),
            bankr_bot_accounts=(),
            bankr_queries=(),
            x_stream_discovery_queries=(),
        )

        self.assertIn(
            (
                "(from:Lennart_up OR from:mmdotgg)",
                "noxa-radar:sniper_account:0",
            ),
            settings.x_stream_rule_specs(),
        )
        self.assertEqual(
            settings.account_channels()["lennart_up"],
            "sniper_account",
        )
        self.assertIn("from:Lennart_up", settings.account_query())

    def test_sniper_environment_overrides_require_explicit_live_confirmation(self):
        environment = {
            "SNIPER_X_ACCOUNTS": "@alpha, beta",
            "SNIPER_WALLET_SLOT": "wallet-07",
            "SNIPER_AMOUNT_IN_RAW": "123000000",
            "SNIPER_MIN_AMOUNT_OUT_RAW": "2",
            "SNIPER_SESSION_SPEND_LIMIT_RAW": "456000000",
            "SNIPER_SUBMIT_URL": "https://submit.example",
            "SNIPER_READ_RPC_URL": "wss://read.example",
            "SNIPER_LIVE_CONFIRMATION": SNIPER_LIVE_CONFIRMATION_PHRASE,
        }
        with patch.dict(os.environ, environment):
            settings = load_hotspot_settings()

        self.assertEqual(settings.sniper_accounts, ("alpha", "beta"))
        self.assertEqual(settings.sniper_wallet_slot, "wallet-07")
        self.assertEqual(settings.sniper_amount_in_raw, 123_000_000)
        self.assertEqual(settings.sniper_min_amount_out_raw, 2)
        self.assertEqual(settings.sniper_session_spend_limit_raw, 456_000_000)
        self.assertEqual(settings.sniper_submit_url, "https://submit.example")
        with patch.dict(os.environ, environment):
            self.assertEqual(settings.sniper_read_rpc_url, "wss://read.example")
            self.assertTrue(settings.sniper_live_confirmed)

    def test_sniper_minimum_output_cannot_be_zero(self):
        with patch.dict(os.environ, {"SNIPER_MIN_AMOUNT_OUT_RAW": "0"}):
            with self.assertRaisesRegex(ValueError, "must be at least 1"):
                load_hotspot_settings()

    def test_sniper_prefers_explicit_http_drpc_for_reads_when_wss_is_also_set(self):
        environment = {
            "ROBINHOOD_HTTP_URL": "https://http.drpc.example/key",
            "ROBINHOOD_WSS_URL": "wss://wss.drpc.example/key",
        }
        with patch.dict(os.environ, environment):
            settings = load_hotspot_settings()
            self.assertEqual(
                settings.sniper_read_rpc_url,
                "https://http.drpc.example/key",
            )

    def test_verified_robinhood_accounts_are_monitored_and_always_three(self):
        settings = load_hotspot_settings()
        expected = {
            "drao",
            "robinhoodcrypto",
            "shivverma",
            "norachantweets",
            "vladtenev",
            "grantbradford",
            "dangallagherdc",
            "abhishekf96",
            "stevequirk_",
            "askrobinhood",
            "spintopeyronel",
            "jbmackenzie_",
            "johannkerbrat",
            "robinhoodcomms",
            "tbsversion",
            "robinhoodapp_eu",
            "robinhood_uk",
            "stephguildnyc",
            "patdunn",
            "cctdaniel",
            "garretjshaw",
            "njmacrae",
            "azakharov",
            "lokpray",
        }
        monitored = {
            account.lower()
            for account in (*settings.fast_accounts, *settings.watch_accounts)
        }
        always_three = {account.lower() for account in settings.always_three_accounts}

        self.assertLessEqual(expected, monitored)
        self.assertLessEqual(expected, always_three)

    def test_editorial_sources_are_monitored(self):
        settings = load_hotspot_settings()
        self.assertIn("Forbes", settings.watch_accounts)
        self.assertIn("Forbes", settings.editorial_accounts)

    def test_account_sources_include_reposts(self):
        settings = HotspotSettings(
            sniper_accounts=(),
            fast_accounts=("priority",),
            watch_accounts=("watched",),
            narrative_accounts=(),
            meme_accounts=(),
            ecosystem_accounts=(),
            bankr_bot_accounts=(),
        )
        self.assertEqual(
            settings.account_query(),
            "(from:priority OR from:watched)",
        )
        account_rule = settings.x_stream_rules()[0]
        self.assertNotIn("-is:retweet", account_rule)
        self.assertNotIn("-is:reply", account_rule)

    def test_stream_has_dedicated_command_and_narrative_channels(self):
        settings = HotspotSettings(
            fast_accounts=(),
            watch_accounts=(),
            narrative_accounts=("scout",),
            meme_accounts=(),
            ecosystem_accounts=(),
            bankr_queries=("to:bankrbot launch",),
            x_stream_discovery_queries=(),
        )
        specs = settings.x_stream_rule_specs()
        self.assertIn(
            ("(from:scout)", "noxa-radar:narrative_scout:0"), specs
        )
        self.assertIn(
            ("to:bankrbot launch", "noxa-radar:bankr_command:0"), specs
        )

    def test_stream_has_a_dedicated_bankr_reply_author_rule(self):
        settings = HotspotSettings(
            fast_accounts=(),
            watch_accounts=(),
            narrative_accounts=(),
            meme_accounts=(),
            ecosystem_accounts=(),
            bankr_bot_accounts=("bankrbot",),
            bankr_queries=(),
            x_stream_discovery_queries=(),
        )
        self.assertIn(
            ("(from:bankrbot)", "noxa-radar:bankr_reply:0"),
            settings.x_stream_rule_specs(),
        )

    def test_broad_discovery_is_animal_or_explicit_meme_and_filters_reposts(self):
        settings = HotspotSettings()
        self.assertTrue(
            all("-filter:retweets" in query for query in settings.discovery_queries)
        )
        self.assertTrue(
            all(
                "-is:retweet" in query
                for query in settings.x_stream_discovery_queries
            )
        )
        self.assertEqual(len(settings.discovery_queries), 3)
        self.assertEqual(len(settings.x_stream_discovery_queries), 3)
        self.assertTrue(
            all("lang:en" in query for query in settings.x_stream_discovery_queries)
        )
        combined = " ".join(
            (*settings.discovery_queries, *settings.x_stream_discovery_queries)
        ).lower()
        for animal in ("cat", "dog", "frog", "penguin"):
            self.assertIn(animal, combined)
        explicit_rule = settings.x_stream_discovery_queries[2]
        for term in ("memeable", "named", "mascot", "character", "template"):
            self.assertIn(term, explicit_rule)
        for disabled in (
            "reaction video meme",
            "this little guy",
            "literally me",
        ):
            self.assertNotIn(disabled, combined)
        self.assertEqual(
            settings.bankr_queries,
            ("@bankrbot",),
        )
        self.assertEqual(settings.trend_countries, ("United States",))

    def test_discovery_rules_have_stable_source_names_and_fixed_meme_accounts(self):
        settings = load_hotspot_settings()
        specs = settings.x_stream_rule_specs()
        self.assertIn(
            (
                settings.x_stream_discovery_queries[0],
                "noxa-radar:meme_discovery:animal_media",
            ),
            specs,
        )
        self.assertIn(
            (
                settings.x_stream_discovery_queries[1],
                "noxa-radar:meme_discovery:animal_cat_media",
            ),
            specs,
        )
        self.assertIn(
            (
                settings.x_stream_discovery_queries[2],
                "noxa-radar:meme_discovery:explicit_meme",
            ),
            specs,
        )
        self.assertFalse(
            any(
                tag.endswith(
                    ("reaction_media", "named_object", "viral_media")
                )
                for _, tag in specs
            )
        )
        self.assertEqual(
            settings.account_channels()["prguitarman"],
            "meme_account",
        )

    def test_animal_and_ecosystem_discovery_are_content_rules(self):
        settings = load_hotspot_settings()
        animal_rule = settings.x_stream_discovery_queries[0]
        self.assertIn("dog", animal_rule)
        self.assertIn("frog", animal_rule)
        self.assertIn("penguin", animal_rule)
        self.assertEqual(len(settings.ecosystem_discovery_queries), 1)
        ecosystem_rule = settings.ecosystem_discovery_queries[0]
        for term in ("Robinhood", "Flap", "PVE", "Noxa"):
            self.assertIn(term, ecosystem_rule)
        self.assertIn(
            (ecosystem_rule, "noxa-radar:ecosystem_discovery:0"),
            settings.x_stream_rule_specs(),
        )

    def test_hybrid_mode_moves_broad_and_bankr_rules_off_official_x(self):
        with patch.dict(os.environ, {"TWITTERAPI_IO_KEY": "test-key"}):
            settings = HotspotSettings(
                fast_accounts=("priority",),
                watch_accounts=(),
                narrative_accounts=(),
                meme_accounts=(),
                ecosystem_accounts=("bankrbot", "flapdotsh"),
                bankr_bot_accounts=("bankrbot",),
            )
            official = settings.x_stream_rule_specs()
            third_party = settings.twitterapi_io_rule_specs()

        official_values = " ".join(value for value, _ in official)
        official_tags = {tag for _, tag in official}
        third_party_values = {value for value, _ in third_party}
        third_party_tags = {tag for _, tag in third_party}
        self.assertIn("from:priority", official_values)
        self.assertIn("from:flapdotsh", official_values)
        self.assertNotIn("bankrbot", official_values.lower())
        self.assertFalse(
            any("meme_discovery" in tag for tag in official_tags)
        )
        self.assertIn("from:bankrbot 0x", third_party_values)
        self.assertIn(
            "@bankrbot filter:media -from:bankrbot",
            third_party_values,
        )
        self.assertTrue(
            any("meme_discovery" in tag for tag in third_party_tags)
        )
        self.assertTrue(all(len(value) <= 255 for value in third_party_values))

    def test_heat_increment_thresholds_load_from_config(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hotspot.json"
            path.write_text(
                json.dumps(
                    {
                        "heat": {
                            "early_like_delta": 4,
                            "sustained_spread_delta": 2,
                        }
                    }
                ),
                encoding="utf-8",
            )
            settings = load_hotspot_settings(path)
            self.assertEqual(settings.heat.early_like_delta, 4)
            self.assertEqual(settings.heat.early_spread_delta, 1)
            self.assertEqual(settings.heat.sustained_spread_delta, 2)


if __name__ == "__main__":
    unittest.main()
