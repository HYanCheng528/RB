from __future__ import annotations

import unittest

from virtuals_radar.config import Settings
from virtuals_radar.sources import (
    PROJECT_TAX_RECIPIENT_SELECTOR,
    TOTAL_BUY_TAX_SELECTOR,
    TOTAL_SELL_TAX_SELECTOR,
    MarketSources,
    anti_sniper_details,
    anti_sniper_state,
    tax_status,
)


class FakeTaxRpc:
    def __init__(self, *, implemented: bool = True) -> None:
        self.calls = 0
        self.batch_sizes = []
        self.implemented = implemented

    def json(self, url, *, method="GET", body=None, retries=None, **kwargs):
        self.calls += 1
        self.batch_sizes.append(len(body))
        response = []
        for call in body:
            selector = call["params"][0]["data"]
            if not self.implemented:
                response.append(
                    {"jsonrpc": "2.0", "id": call["id"], "error": {"code": -1}}
                )
            elif selector == TOTAL_BUY_TAX_SELECTOR:
                response.append({"jsonrpc": "2.0", "id": call["id"], "result": hex(125)})
            elif selector == TOTAL_SELL_TAX_SELECTOR:
                response.append({"jsonrpc": "2.0", "id": call["id"], "result": hex(250)})
            elif selector == PROJECT_TAX_RECIPIENT_SELECTOR:
                response.append(
                    {
                        "jsonrpc": "2.0",
                        "id": call["id"],
                        "result": "0x" + "00" * 12 + "ab" * 20,
                    }
                )
        return response


def project(**overrides):
    item = {
        "id": 1,
        "tokenAddress": "0x" + "11" * 20,
        "launchInfo": {"antiSniperTaxType": 0},
    }
    item.update(overrides)
    return item


class TaxInspectionTests(unittest.TestCase):
    def test_anti_sniper_type_profiles_and_numeric_strings(self):
        expected = {
            0: (0, "none"),
            1: (60, "buy"),
            2: (98 * 60, "buy"),
            3: (98 * 60, "sell"),
            4: (98 * 60, "both"),
            5: (10 * 60, "buy"),
        }
        for tax_type, (duration, side) in expected.items():
            with self.subTest(tax_type=tax_type):
                self.assertEqual(
                    anti_sniper_details(tax_type),
                    (tax_type, duration, side),
                )
                self.assertEqual(
                    anti_sniper_details(str(tax_type)),
                    (tax_type, duration, side),
                )

    def test_anti_sniper_none_and_unknown_types_remain_unknown(self):
        self.assertEqual(anti_sniper_details(None), (None, None, "unknown"))
        self.assertEqual(anti_sniper_details(99), (99, None, "unknown"))
        self.assertEqual(
            anti_sniper_details("future-mode"),
            ("future-mode", None, "unknown"),
        )

    def test_known_anti_sniper_modes_expire_at_exact_duration_boundary(self):
        launch_at = 10_000
        durations = {
            1: 60,
            2: 98 * 60,
            3: 98 * 60,
            4: 98 * 60,
            5: 10 * 60,
        }
        for tax_type, duration in durations.items():
            item = project(
                launchedAt=launch_at,
                launchInfo={"antiSniperTaxType": tax_type},
            )
            with self.subTest(tax_type=tax_type, moment="last_active_second"):
                self.assertEqual(
                    anti_sniper_state(item, launch_at + duration - 1),
                    (tax_type, "active"),
                )
            with self.subTest(tax_type=tax_type, moment="expiry_boundary"):
                self.assertEqual(
                    anti_sniper_state(item, launch_at + duration),
                    (tax_type, "inactive"),
                )

    def test_type_zero_is_inactive_without_a_launch_timestamp(self):
        self.assertEqual(
            anti_sniper_state(
                project(launchInfo={"antiSniperTaxType": 0}),
                1_000,
            ),
            (0, "inactive"),
        )

    def test_reads_current_buy_and_sell_tax_and_caches(self):
        sources = MarketSources(Settings())
        fake = FakeTaxRpc()
        sources.http = fake
        first = sources.inspect_taxes([project()], checked_at=1_000)[1]
        second = sources.inspect_taxes([project()], checked_at=1_100)[1]
        self.assertEqual(fake.calls, 1)
        self.assertEqual(first["tax_status"], "taxed")
        self.assertEqual(first["buy_tax_bps"], 125)
        self.assertEqual(first["sell_tax_bps"], 250)
        self.assertEqual(first["project_tax_recipient"], "0x" + "ab" * 20)
        self.assertEqual(second["tax_checked_at"], 1_000)

    def test_unimplemented_getters_are_unknown_not_zero(self):
        sources = MarketSources(Settings())
        sources.http = FakeTaxRpc(implemented=False)
        inspected = sources.inspect_taxes([project()], checked_at=1_000)[1]
        self.assertEqual(inspected["tax_status"], "unknown")
        self.assertIsNone(inspected["buy_tax_bps"])
        self.assertIsNone(inspected["sell_tax_bps"])

    def test_tax_rpc_batches_stay_below_public_provider_limit(self):
        sources = MarketSources(Settings())
        fake = FakeTaxRpc()
        sources.http = fake
        projects = [
            project(id=index, tokenAddress=f"0x{index:040x}")
            for index in range(1, 26)
        ]
        inspected = sources.inspect_taxes(projects, checked_at=1_000)
        self.assertEqual(len(inspected), 25)
        self.assertEqual(fake.calls, 3)
        self.assertEqual(fake.batch_sizes, [30, 30, 15])

    def test_active_or_indeterminate_anti_sniper_is_unsafe(self):
        active_type, active_state = anti_sniper_state(
            project(
                launchedAt="1970-01-01T00:16:20Z",
                launchInfo={"antiSniperTaxType": 1},
            ),
            1_000,
        )
        self.assertEqual(active_type, 1)
        self.assertEqual(active_state, "active")
        self.assertEqual(tax_status(0, 0, active_state), "unsafe_anti_sniper")
        _, unknown_state = anti_sniper_state(
            project(launchInfo={"antiSniperTaxType": 7}), 1_000
        )
        self.assertEqual(unknown_state, "unknown")
        self.assertEqual(tax_status(0, 0, unknown_state), "unsafe_anti_sniper")

    def test_expired_known_mode_can_use_onchain_tax(self):
        _, state = anti_sniper_state(
            project(
                launchedAt="1970-01-01T00:15:00Z",
                launchInfo={"antiSniperTaxType": 1},
            ),
            1_000,
        )
        self.assertEqual(state, "inactive")
        self.assertEqual(tax_status(0, 0, state), "safe")

    def test_expired_type_four_is_not_unsafe_due_to_anti_sniper(self):
        _, state = anti_sniper_state(
            project(
                launchedAt=10_000,
                launchInfo={"antiSniperTaxType": 4},
            ),
            10_000 + 98 * 60,
        )
        self.assertEqual(state, "inactive")
        self.assertEqual(tax_status(0, 0, state), "safe")
        self.assertEqual(tax_status(125, 250, state), "taxed")

    def test_missing_launch_info_is_not_assumed_inactive(self):
        _, state = anti_sniper_state(project(launchInfo=None), 1_000)
        self.assertEqual(state, "unknown")
        self.assertEqual(tax_status(0, 0, state), "unsafe_anti_sniper")


if __name__ == "__main__":
    unittest.main()
