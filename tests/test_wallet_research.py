import unittest

from research_wallets import TransferEdge, decode_swap_amounts, trace_wallet


def swap_log(words: list[int]) -> dict[str, str]:
    return {"data": "0x" + "".join(f"{word:064x}" for word in words)}


class WalletResearchTests(unittest.TestCase):
    def test_decodes_curve_buy_and_sell(self) -> None:
        self.assertEqual(decode_swap_amounts(swap_log([0, 50, 10, 0]), "curve", 0), ("buy", 50, 10))
        self.assertEqual(decode_swap_amounts(swap_log([50, 0, 0, 12]), "curve", 0), ("sell", 50, 12))

    def test_decodes_v2_when_base_is_token_one(self) -> None:
        self.assertEqual(decode_swap_amounts(swap_log([10, 0, 0, 50]), "dex", 1), ("buy", 50, 10))
        self.assertEqual(decode_swap_amounts(swap_log([0, 50, 12, 0]), "dex", 1), ("sell", 50, 12))

    def test_traces_routed_buy_to_terminal_wallet(self) -> None:
        pair = "0x" + "11" * 20
        router = "0x" + "22" * 20
        wallet = "0x" + "33" * 20
        edges = [
            TransferEdge(pair, router, 1_000, 4),
            TransferEdge(router, wallet, 995, 8),
        ]
        self.assertEqual(trace_wallet(edges, pair, 1_000, "buy"), (wallet, True))

    def test_traces_routed_sell_to_origin_wallet(self) -> None:
        pair = "0x" + "11" * 20
        router = "0x" + "22" * 20
        wallet = "0x" + "33" * 20
        edges = [
            TransferEdge(wallet, router, 1_000, 4),
            TransferEdge(router, pair, 995, 8),
        ]
        self.assertEqual(trace_wallet(edges, pair, 995, "sell"), (wallet, True))


if __name__ == "__main__":
    unittest.main()
