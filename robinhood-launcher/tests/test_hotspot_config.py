from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from hotspot_radar.config import HotspotSettings, load_hotspot_settings


class HotspotConfigTests(unittest.TestCase):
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
            fast_accounts=("priority",),
            watch_accounts=("watched",),
            narrative_accounts=(),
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
            ecosystem_accounts=(),
            bankr_bot_accounts=("bankrbot",),
            bankr_queries=(),
            x_stream_discovery_queries=(),
        )
        self.assertIn(
            ("(from:bankrbot)", "noxa-radar:bankr_reply:0"),
            settings.x_stream_rule_specs(),
        )

    def test_broad_discovery_still_filters_reposts(self):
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
        self.assertEqual(len(settings.x_stream_discovery_queries), 3)
        self.assertTrue(
            all("lang:en" in query for query in settings.x_stream_discovery_queries)
        )
        self.assertEqual(
            settings.bankr_queries,
            ("@bankrbot",),
        )
        self.assertEqual(settings.trend_countries, ("United States",))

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
