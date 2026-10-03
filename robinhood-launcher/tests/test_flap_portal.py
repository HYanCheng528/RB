from __future__ import annotations

import unittest

from hotspot_radar.portal import (
    NEW_TOKEN_V6_SELECTOR,
    decode_new_token_v6,
    encode_new_token_v6,
    predict_clone_address,
    reference_launch_params,
)


class FlapPortalTests(unittest.TestCase):
    def test_selector_matches_reference_transactions(self):
        self.assertEqual(NEW_TOKEN_V6_SELECTOR.hex(), "8cb5772c")

    def test_known_salt_predicts_known_tax_token(self):
        salt = bytes.fromhex(
            "840fe73a02e3823eb361f5eaec020970"
            "8b665f46c0e43772b2c3f310e8594c4c"
        )
        self.assertEqual(
            predict_clone_address(salt).lower(),
            "0x1bf77e888c8e7b11c25a1fe69eb15e68729c7777",
        )

    def test_reference_parameters_round_trip_unicode_and_small_initial_buy(self):
        params = reference_launch_params(
            name="趁热打铁",
            symbol="趁热打铁",
            metadata_cid="bafkreitest",
            beneficiary="0x502a37ec82439c5a9c963a4192d6da96c49e3617",
            salt=bytes.fromhex("11" * 32),
        )
        decoded = decode_new_token_v6(encode_new_token_v6(params))
        self.assertEqual(decoded[0], "趁热打铁")
        self.assertEqual(decoded[1], "趁热打铁")
        self.assertEqual(decoded[7], 10_000_000_000_000)
        self.assertEqual(decoded[14:16], (200, 200))
        self.assertEqual(decoded[25], 6)


if __name__ == "__main__":
    unittest.main()
