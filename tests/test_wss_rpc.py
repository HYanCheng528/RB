from __future__ import annotations

import unittest
from unittest.mock import Mock

from hexbytes import HexBytes

from hotspot_radar.wss_rpc import WssRpcClient


class WssRpcTests(unittest.TestCase):
    def test_raw_bytes_receive_one_hex_prefix(self) -> None:
        client = WssRpcClient("wss://rpc.example")
        client.call = Mock(return_value="0xhash")  # type: ignore[method-assign]
        self.assertEqual(client.send_raw_transaction(bytes.fromhex("1234")), "0xhash")
        client.call.assert_called_once_with("eth_sendRawTransaction", ["0x1234"])

    def test_hexbytes_existing_prefix_is_not_duplicated(self) -> None:
        client = WssRpcClient("wss://rpc.example")
        client.call = Mock(return_value="0xhash")  # type: ignore[method-assign]
        self.assertEqual(client.send_raw_transaction(HexBytes("0x1234")), "0xhash")
        client.call.assert_called_once_with("eth_sendRawTransaction", ["0x1234"])


if __name__ == "__main__":
    unittest.main()
