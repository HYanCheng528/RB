from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch

from hotspot_radar.http_rpc import HttpRpcClient


class HttpRpcTests(unittest.TestCase):
    def test_call_uses_http_json_rpc(self) -> None:
        client = HttpRpcClient("https://rpc.example")
        response = io.BytesIO(
            json.dumps({"jsonrpc": "2.0", "id": 1, "result": "0x1237"}).encode()
        )
        with patch("hotspot_radar.http_rpc.urlopen", return_value=response) as opened:
            self.assertEqual(client.chain_id(), 4663)
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, "https://rpc.example")

    def test_batch_call_restores_request_order(self) -> None:
        client = HttpRpcClient("https://rpc.example")
        response = io.BytesIO(
            json.dumps(
                [
                    {"jsonrpc": "2.0", "id": 2, "result": "second"},
                    {"jsonrpc": "2.0", "id": 1, "result": "first"},
                ]
            ).encode()
        )
        with patch("hotspot_radar.http_rpc.urlopen", return_value=response):
            result = client.batch_call(
                [("first_method", []), ("second_method", [])]
            )
        self.assertEqual(result, ["first", "second"])


if __name__ == "__main__":
    unittest.main()
