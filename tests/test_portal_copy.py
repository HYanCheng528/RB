from __future__ import annotations

import unittest

from eth_abi import encode

from hotspot_radar.portal_copy import (
    TOKEN_CREATED_TYPES,
    PortalCopyMonitor,
    candidate_from_creation,
)
from hotspot_radar.wss_rpc import WssRpcError


PORTAL = "0x26605f322f7ff986f381bb9a6e3f5dab0beaeb09"


def creation_log(
    *,
    token: str,
    timestamp: int,
    name: str = "Source Coin",
    symbol: str = "SOURCE",
    cid: str = "bafkreisource",
    block: int = 102,
) -> dict[str, str]:
    data = encode(
        TOKEN_CREATED_TYPES,
        [
            timestamp,
            "0x" + "11" * 20,
            1,
            token,
            name,
            symbol,
            cid,
        ],
    )
    return {
        "transactionHash": "0x" + "22" * 32,
        "blockNumber": hex(block),
        "logIndex": "0x1",
        "data": "0x" + data.hex(),
    }


class FakeRpc:
    def __init__(self, latest: int, logs: list[dict[str, str]]) -> None:
        self.latest = latest
        self.logs = logs
        self.calls: list[tuple[str, object]] = []

    def batch_call(self, calls):
        return [hex(4663), "0x01"]

    def call(self, method, params=None):
        self.calls.append((method, params))
        if method == "eth_blockNumber":
            return hex(self.latest)
        if method == "eth_getLogs":
            return self.logs
        raise AssertionError(method)

    def close(self) -> None:
        return None


class FakeBlockscout:
    def __init__(self, latest: int, logs: list[dict[str, str]]) -> None:
        self.latest = latest
        self.logs = logs
        self.from_blocks: list[int] = []

    def latest_block(self) -> int:
        return self.latest

    def token_created_logs(self, *, portal_address: str, from_block: int):
        self.from_blocks.append(from_block)
        return self.logs

    def close(self) -> None:
        return None


class FakeSubscriber:
    def __init__(
        self,
        *,
        heads: list[int],
        messages: list[dict[str, str] | None | Exception],
    ) -> None:
        self.heads = list(heads)
        self.messages = list(messages)
        self.connected = False
        self.preflight_calls = 0
        self.connect_calls = 0
        self.receive_calls = 0
        self.disconnect_calls = 0

    def preflight(self) -> int:
        self.preflight_calls += 1
        return self.heads[0]

    def connect(self) -> int:
        self.connect_calls += 1
        self.connected = True
        index = min(self.connect_calls - 1, len(self.heads) - 1)
        return self.heads[index]

    def receive(self, *, timeout: float = 1.0):
        self.receive_calls += 1
        if not self.messages:
            return None
        value = self.messages.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    def disconnect(self) -> None:
        self.disconnect_calls += 1
        self.connected = False

    def close(self) -> None:
        self.disconnect()


class PortalCopyTests(unittest.TestCase):
    def test_wss_is_primary_without_http_polling(self) -> None:
        row = creation_log(
            token="0x" + "33" * 18 + "8888",
            timestamp=1_999,
            block=101,
        )
        subscriber = FakeSubscriber(heads=[100], messages=[row])
        blockscout = FakeBlockscout(101, [row])
        monitor = PortalCopyMonitor(
            wss_url="wss://provider.invalid/key",
            blockscout_url="https://explorer.invalid",
            rpc_url="https://public.invalid",
            portal_address=PORTAL,
            chain_id=4663,
            cursor_block=100,
            subscriber=subscriber,
            blockscout=blockscout,
            rpc=FakeRpc(101, []),
        )

        events = monitor.poll(now=2_000)

        self.assertEqual(len(events), 1)
        self.assertEqual(blockscout.from_blocks, [])
        self.assertEqual(subscriber.preflight_calls, 1)
        self.assertEqual(subscriber.connect_calls, 1)
        state = monitor.state(enabled=True, thread_alive=True)
        self.assertEqual(state["transport"], "wss_subscription")
        self.assertTrue(state["wss_connected"])
        self.assertEqual(state["gap_fills"], 0)

    def test_wss_reconnect_backfills_gap_once(self) -> None:
        row = creation_log(
            token="0x" + "33" * 18 + "8888",
            timestamp=1_999,
            block=102,
        )
        subscriber = FakeSubscriber(
            heads=[100, 103],
            messages=[WssRpcError("socket closed")],
        )
        blockscout = FakeBlockscout(103, [row])
        monitor = PortalCopyMonitor(
            wss_url="wss://provider.invalid/key",
            blockscout_url="https://explorer.invalid",
            rpc_url="https://public.invalid",
            portal_address=PORTAL,
            chain_id=4663,
            cursor_block=100,
            subscriber=subscriber,
            blockscout=blockscout,
            rpc=FakeRpc(103, []),
        )

        with self.assertRaises(WssRpcError):
            monitor.poll(now=2_000)
        events = monitor.poll(now=2_000)

        self.assertEqual(len(events), 1)
        self.assertEqual(blockscout.from_blocks, [100])
        state = monitor.state(enabled=True, thread_alive=True)
        self.assertEqual(state["wss_reconnects"], 1)
        self.assertEqual(state["gap_fills"], 1)
        self.assertEqual(state["transport"], "wss_subscription")

    def test_disconnect_closes_wss_subscription(self) -> None:
        subscriber = FakeSubscriber(heads=[100], messages=[None])
        monitor = PortalCopyMonitor(
            wss_url="wss://provider.invalid/key",
            portal_address=PORTAL,
            chain_id=4663,
            cursor_block=100,
            subscriber=subscriber,
        )

        monitor.poll(now=2_000)
        monitor.disconnect()

        self.assertFalse(subscriber.connected)
        self.assertGreaterEqual(subscriber.disconnect_calls, 1)
        self.assertEqual(
            monitor.state(enabled=False, thread_alive=False)["transport"],
            "wss_disconnected",
        )

    def test_blockscout_is_primary_and_caps_stale_cursor(self) -> None:
        blockscout = FakeBlockscout(
            1_000,
            [
                creation_log(
                    token="0x" + "33" * 18 + "8888",
                    timestamp=1_999,
                    block=999,
                )
            ],
        )
        rpc = FakeRpc(1_000, [])
        monitor = PortalCopyMonitor(
            blockscout_url="https://explorer.invalid",
            rpc_url="https://public.invalid",
            portal_address=PORTAL,
            chain_id=4663,
            cursor_block=1,
            max_backfill_blocks=100,
            blockscout=blockscout,
            rpc=rpc,
        )

        events = monitor.poll(now=2_000)

        self.assertEqual(len(events), 1)
        self.assertEqual(blockscout.from_blocks, [901])
        self.assertEqual(rpc.calls, [])
        self.assertEqual(
            monitor.state(enabled=True, thread_alive=True)["transport"],
            "blockscout_http",
        )

    def test_first_poll_starts_at_head_without_historical_launches(self) -> None:
        rpc = FakeRpc(
            100,
            [creation_log(token="0x" + "33" * 18 + "8888", timestamp=1_000)],
        )
        monitor = PortalCopyMonitor(
            rpc_url="https://public.invalid",
            portal_address=PORTAL,
            chain_id=4663,
            cursor_block=0,
            rpc=rpc,
        )

        self.assertEqual(monitor.poll(now=1_000), [])
        self.assertEqual(monitor.cursor_block, 100)
        self.assertEqual([method for method, _ in rpc.calls], ["eth_blockNumber"])

    def test_poll_accepts_only_fresh_8888_standard_tokens(self) -> None:
        standard = creation_log(
            token="0x" + "33" * 18 + "8888",
            timestamp=1_999,
        )
        taxed = creation_log(
            token="0x" + "44" * 18 + "7777",
            timestamp=1_999,
        )
        stale = creation_log(
            token="0x" + "55" * 18 + "8888",
            timestamp=1_700,
        )
        rpc = FakeRpc(102, [standard, taxed, stale])
        monitor = PortalCopyMonitor(
            rpc_url="https://public.invalid",
            portal_address=PORTAL,
            chain_id=4663,
            cursor_block=100,
            max_age_seconds=120,
            rpc=rpc,
        )

        events = monitor.poll(now=2_000)

        self.assertEqual(len(events), 1)
        self.assertTrue(events[0].token.endswith("8888"))
        self.assertEqual(monitor.cursor_block, 102)

    def test_candidate_reuses_metadata_and_has_one_wallet_one_version(self) -> None:
        rpc = FakeRpc(
            102,
            [
                creation_log(
                    token="0x" + "33" * 18 + "8888",
                    timestamp=1_999,
                    name="Exact Source",
                    symbol="EXACT",
                )
            ],
        )
        monitor = PortalCopyMonitor(
            rpc_url="https://public.invalid",
            portal_address=PORTAL,
            chain_id=4663,
            cursor_block=100,
            rpc=rpc,
        )
        creation = monitor.poll(now=2_000)[0]

        candidate = candidate_from_creation(creation, fetched_at=2_000)

        self.assertEqual(candidate.suggested_name, "Exact Source")
        self.assertEqual(candidate.suggested_symbol, "EXACT")
        self.assertEqual(candidate.source_metadata_cid, "bafkreisource")
        self.assertEqual(len(candidate.variant_plan), 1)
        self.assertEqual(candidate.variant_plan[0]["wallet_position"], 1)
        self.assertEqual(
            candidate.variant_policy["profile"],
            "portal_8888_exact_single",
        )


if __name__ == "__main__":
    unittest.main()
