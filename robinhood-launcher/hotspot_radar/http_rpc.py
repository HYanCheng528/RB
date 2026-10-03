from __future__ import annotations

import json
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .wss_rpc import WssRpcError


class HttpRpcError(WssRpcError):
    pass


def hex_quantity(value: int) -> str:
    if value < 0:
        raise ValueError("RPC quantities cannot be negative")
    return hex(value)


class HttpRpcClient:
    """Small stateless JSON-RPC client for explicit HTTP-only operations."""

    def __init__(self, url: str, timeout: int = 20, retries: int = 2) -> None:
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError("Robinhood RPC URL must use http:// or https://")
        self.url = url
        self.timeout = timeout
        self.retries = max(0, retries)
        self._request_id = 0

    def close(self) -> None:
        return None

    def _post(self, payload: bytes) -> Any:
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            request = Request(
                self.url,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": "Mozilla/5.0 RobinhoodFlapLauncher/0.2",
                },
                method="POST",
            )
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except HttpRpcError:
                raise
            except (HTTPError, URLError, OSError, TimeoutError, ValueError) as exc:
                last_error = exc
                if attempt < self.retries:
                    time.sleep(0.5 * (attempt + 1))
        raise HttpRpcError(f"HTTP RPC transport failed: {last_error}") from last_error

    @staticmethod
    def _result(method: str, value: Any) -> Any:
        if value.get("error"):
            error = value["error"]
            message = (
                error.get("message", "unknown RPC error")
                if isinstance(error, dict)
                else str(error)
            )
            raise HttpRpcError(f"{method} failed: {message}")
        return value.get("result")

    def call(self, method: str, params: list[Any] | None = None) -> Any:
        self._request_id += 1
        request_id = self._request_id
        payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params or [],
            },
            separators=(",", ":"),
        ).encode("utf-8")
        value = self._post(payload)
        if not isinstance(value, dict) or value.get("id") != request_id:
            raise HttpRpcError(f"{method} returned a mismatched request id")
        return self._result(method, value)

    def batch_call(
        self,
        calls: list[tuple[str, list[Any]]],
    ) -> list[Any]:
        if not calls:
            return []
        requests: list[dict[str, Any]] = []
        methods: dict[int, str] = {}
        order: list[int] = []
        for method, params in calls:
            self._request_id += 1
            request_id = self._request_id
            methods[request_id] = method
            order.append(request_id)
            requests.append(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params,
                }
            )
        payload = json.dumps(requests, separators=(",", ":")).encode("utf-8")
        value = self._post(payload)
        if not isinstance(value, list):
            raise HttpRpcError("batch request returned a non-list response")
        responses = {
            int(item.get("id")): item
            for item in value
            if isinstance(item, dict) and item.get("id") is not None
        }
        if set(responses) != set(order):
            raise HttpRpcError("batch request returned mismatched request ids")
        return [
            self._result(methods[request_id], responses[request_id])
            for request_id in order
        ]

    def chain_id(self) -> int:
        return int(self.call("eth_chainId"), 16)

    def code(self, address: str, block: str = "latest") -> str:
        return str(self.call("eth_getCode", [address, block]) or "0x")

    def balance(self, address: str, block: str = "latest") -> int:
        return int(self.call("eth_getBalance", [address, block]), 16)

    def transaction_count(self, address: str, block: str = "pending") -> int:
        return int(self.call("eth_getTransactionCount", [address, block]), 16)

    def gas_price(self) -> int:
        return int(self.call("eth_gasPrice"), 16)

    def estimate_gas(self, transaction: dict[str, Any]) -> int:
        return int(self.call("eth_estimateGas", [transaction]), 16)

    def send_raw_transaction(self, raw_transaction: bytes | str) -> str:
        value = (
            raw_transaction
            if isinstance(raw_transaction, str)
            else raw_transaction.hex()
        )
        if not value.startswith("0x"):
            value = "0x" + value
        return str(self.call("eth_sendRawTransaction", [value]))

    def receipt(self, tx_hash: str) -> dict[str, Any] | None:
        value = self.call("eth_getTransactionReceipt", [tx_hash])
        return dict(value) if isinstance(value, dict) else None

    def transaction(self, tx_hash: str) -> dict[str, Any] | None:
        value = self.call("eth_getTransactionByHash", [tx_hash])
        return dict(value) if isinstance(value, dict) else None

    def wait_for_receipt(
        self,
        tx_hash: str,
        *,
        timeout: int = 90,
        poll_seconds: float = 2.0,
    ) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            receipt = self.receipt(tx_hash)
            if receipt is not None:
                return receipt
            time.sleep(poll_seconds)
        return None
