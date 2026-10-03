import unittest

from virtuals_radar.wallet_watch import (
    SWAP_CURVE_TOPIC,
    SWAP_V2_TOPIC,
    TRANSFER_TOPIC,
    WalletWatch,
    _curve_side,
    _watch_topic,
)


def event(words: list[int]) -> dict[str, str]:
    return {"data": "0x" + "".join(f"{word:064x}" for word in words)}


class WalletWatchTests(unittest.TestCase):
    def test_curve_side(self) -> None:
        self.assertEqual(_curve_side(event([0, 100, 20, 0])), "buy")
        self.assertEqual(_curve_side(event([100, 0, 0, 20])), "sell")

    def test_watch_topic_pads_address(self) -> None:
        address = "0x" + "ab" * 20
        topic = _watch_topic(address)
        self.assertEqual(len(topic), 66)
        self.assertTrue(topic.endswith("ab" * 20))

    def test_log_requests_are_block_chunked_and_can_omit_address(self) -> None:
        watcher = WalletWatch.__new__(WalletWatch)
        calls = []

        def rpc(method, params):
            calls.append(params[0])
            return []

        watcher._rpc = rpc
        watcher._logs(["0x" + "11" * 20], [TRANSFER_TOPIC], 1, 45_000)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0]["fromBlock"], hex(1))
        self.assertEqual(calls[-1]["toBlock"], hex(45_000))
        calls.clear()
        watcher._logs([], [TRANSFER_TOPIC], 1, 1)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("address", calls[0])

    def test_dex_only_project_is_found_by_global_transfer_and_receipt(self) -> None:
        watcher = WalletWatch.__new__(WalletWatch)
        wallet = "0x" + "aa" * 20
        token = "0x" + "11" * 20
        pair = "0x" + "22" * 20
        tx_hash = "0x" + "33" * 32
        watcher.wallets = {
            wallet: {"address": wallet, "cluster": wallet, "style": "sniper"}
        }
        watcher.lookback_blocks = 6_000
        watcher._load = lambda: None
        watcher._block_timestamp = lambda block: 1_234
        transfer_logs = [
            {
                "address": token,
                "transactionHash": tx_hash,
                "blockNumber": hex(9_900),
                "logIndex": hex(index),
                "topics": [
                    TRANSFER_TOPIC,
                    _watch_topic("0x" + "bb" * 20),
                    _watch_topic(wallet),
                ],
                "data": "0x" + f"{amount:064x}",
            }
            for index, amount in ((1, 5), (2, 7))
        ]

        def logs(addresses, topics, from_block, to_block):
            if topics[0] == SWAP_CURVE_TOPIC:
                return []
            if len(topics) == 3:
                return transfer_logs
            return []

        watcher._logs = logs
        watcher._receipt_logs = lambda tx: [
            {"address": pair, "topics": [SWAP_V2_TOPIC]}
        ]
        activity = watcher.scan(
            [
                {
                    "id": 7,
                    "name": "Dex only",
                    "symbol": "DEX",
                    "tokenAddress": token,
                    "lpAddress": pair,
                }
            ],
            10_000,
            from_block=9_000,
            signal_project_ids={7},
        )[7]
        self.assertEqual(activity["smart_wallet_buys_10m"], 1)
        self.assertEqual(len(activity["smart_wallet_trade_events_all"]), 1)
        trade = activity["smart_wallet_trade_events_all"][0]
        self.assertEqual(trade["token_amount_raw"], "12")
        self.assertEqual(trade["transfer_log_count"], 2)
        self.assertEqual(trade["block_timestamp"], 1_234)
        self.assertEqual(trade["venue"], "dex")


if __name__ == "__main__":
    unittest.main()
