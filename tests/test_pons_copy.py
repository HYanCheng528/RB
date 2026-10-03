from __future__ import annotations

import unittest

from eth_abi import encode

from hotspot_radar.pons_copy import (
    LAUNCH_TOKEN_INPUT_TYPES,
    LAUNCH_TOKEN_SELECTOR,
    PONS_FACTORY_ADDRESS,
    TOKEN_LAUNCHED_DATA_TYPES,
    TOKEN_LAUNCHED_TOPIC,
    PonsCopyMonitor,
    candidate_from_signal,
    decode_launch_token_input,
    decode_token_launched,
)


TRUSTED = "0x8e6528dd780bcf5448a7714d5f545576398ba882"
UNTRUSTED = "0x1111111111111111111111111111111111111111"
TOKEN = "0x2222222222222222222222222222222222222222"
DEX_FACTORY = "0x3333333333333333333333333333333333333333"
PAIR = "0x4444444444444444444444444444444444444444"
POOL = "0x5555555555555555555555555555555555555555"


def topic_address(address: str) -> str:
    return "0x" + address.lower().removeprefix("0x").rjust(64, "0")


def launch_log(*, deployer: str, initial_buy_wei: int) -> dict[str, object]:
    return {
        "topics": [
            TOKEN_LAUNCHED_TOPIC,
            topic_address(TOKEN),
            topic_address(deployer),
            topic_address(DEX_FACTORY),
        ],
        "data": "0x"
        + encode(
            TOKEN_LAUNCHED_DATA_TYPES,
            [PAIR, POOL, 0, 0, 7, 1_000, initial_buy_wei],
        ).hex(),
        "transactionHash": "0x" + "ab" * 32,
        "blockNumber": hex(123),
        "logIndex": hex(4),
    }


def launch_input() -> str:
    params = (
        "Exact Pons Meme",
        "EXACT",
        "ipfs://bafkreisourceimage",
        "Original Pons description",
        ("https://x.com/source/status/1", "", "", "", ""),
        UNTRUSTED,
    )
    return "0x" + LAUNCH_TOKEN_SELECTOR + encode(
        LAUNCH_TOKEN_INPUT_TYPES,
        [params, 0, 0, bytes.fromhex("11" * 32)],
    ).hex()


class FakeSubscriber:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.rows = list(rows)
        self.connected = False
        self.preflight_calls = 0

    def preflight(self) -> int:
        self.preflight_calls += 1
        return 122

    def connect(self) -> int:
        self.connected = True
        return 123

    def receive(self, *, timeout: float = 1.0):
        del timeout
        return self.rows.pop(0) if self.rows else None

    def disconnect(self) -> None:
        self.connected = False


class FakeRpc:
    def transaction(self, tx_hash: str):
        self.tx_hash = tx_hash
        return {"to": PONS_FACTORY_ADDRESS, "input": launch_input()}

    def close(self) -> None:
        pass


class PonsCopyTests(unittest.TestCase):
    def test_union_rule_is_trusted_or_at_least_half_eth(self) -> None:
        threshold = 500_000_000_000_000_000
        rows = [
            {
                "token": "0xTrusted",
                "deployer": TRUSTED,
                "initialBuyWei": "0",
                "name": "Trusted",
                "symbol": "TRUST",
                "launchedAt": 100,
            },
            {
                "token": "0xBoundary",
                "deployer": UNTRUSTED,
                "initialBuyWei": str(threshold),
                "name": "Boundary",
                "symbol": "BOUND",
                "launchedAt": 100,
            },
            {
                "token": "0xLarge",
                "deployer": UNTRUSTED,
                "initialBuyWei": str(threshold + 1),
                "name": "Large",
                "symbol": "LARGE",
                "launchedAt": 100,
            },
        ]
        monitor = PonsCopyMonitor(
            api_base="https://pons.example",
            trusted_deployers=(TRUSTED,),
            initial_buy_threshold_wei=threshold,
            fetch_json=lambda path: rows,
        )

        signals = monitor.poll(now=105)

        self.assertEqual(
            [item.launch.token for item in signals],
            ["0xtrusted", "0xboundary", "0xlarge"],
        )
        self.assertEqual(signals[0].reasons, ("pons_trusted_deployer",))
        self.assertEqual(signals[1].reasons, ("pons_initial_buy_gte_threshold",))
        self.assertEqual(signals[2].reasons, ("pons_initial_buy_gte_threshold",))
        self.assertEqual(monitor.poll(now=106), ())

    def test_wss_event_decodes_launch_metadata_and_builds_single_copy(self) -> None:
        subscriber = FakeSubscriber(
            [launch_log(deployer=UNTRUSTED, initial_buy_wei=500_000_000_000_000_001)]
        )
        rpc = FakeRpc()
        monitor = PonsCopyMonitor(
            wss_url="wss://rpc.example",
            api_base="",
            subscriber=subscriber,
            rpc=rpc,
        )

        signals = monitor.poll(now=1_000)

        self.assertEqual(len(signals), 1)
        launch = signals[0].launch
        self.assertEqual(launch.name, "Exact Pons Meme")
        self.assertEqual(launch.symbol, "EXACT")
        self.assertEqual(launch.initial_buy_wei, 500_000_000_000_000_001)
        candidate = candidate_from_signal(signals[0])
        self.assertEqual(candidate.state, "ready")
        self.assertEqual(candidate.auto_action, "launch")
        self.assertEqual(candidate.category, "pons_copy")
        self.assertEqual(candidate.source_token_address, TOKEN)
        self.assertEqual(len(candidate.variant_plan), 1)
        self.assertEqual(candidate.variant_policy["wallet_count"], 1)
        self.assertEqual(
            candidate.selected_image_url,
            "https://ipfs.io/ipfs/bafkreisourceimage",
        )

    def test_decoders_reject_wrong_selector_and_preserve_event_amount(self) -> None:
        event = decode_token_launched(
            launch_log(deployer=TRUSTED, initial_buy_wei=123),
            observed_at=999,
        )
        self.assertEqual(event.token, TOKEN)
        self.assertEqual(event.deployer, TRUSTED)
        self.assertEqual(event.initial_buy_wei, 123)
        metadata = decode_launch_token_input(launch_input())
        self.assertEqual(metadata["social_urls"], ("https://x.com/source/status/1",))
        with self.assertRaises(ValueError):
            decode_launch_token_input("0xdeadbeef")


if __name__ == "__main__":
    unittest.main()
