from __future__ import annotations

import json
import threading
import time
from typing import Any

import websocket


class WssRpcError(RuntimeError):
    pass


def hex_quantity(value: int) -> str:
    if value < 0:
        raise ValueError("RPC quantities cannot be negative")
    return hex(value)


class WssRpcClient:
    """Small persistent JSON-RPC client that never falls back to HTTP."""

    def __init__(self, url: str, timeout: int = 20) -> None:
        if not url.lower().startswith(("ws://", "wss://")):
            raise ValueError("Robinhood RPC URL must use ws:// or wss://")
        self.url = url
        self.timeout = timeout
        self._lock = threading.Lock()
        self._socket: websocket.WebSocket | None = None
        self._request_id = 0

    def _connect(self) -> websocket.WebSocket:
        if self._socket is None or not self._socket.connected:
            self._socket = websocket.create_connection(
                self.url,
                timeout=self.timeout,
                enable_multithread=True,
            )
        return self._socket

    def close(self) -> None:
        with self._lock:
            if self._socket is not None:
                try:
                    self._socket.close()
                finally:
                    self._socket = None

    def call(self, method: str, params: list[Any] | None = None) -> Any:
        with self._lock:
            last_error: Exception | None = None
            for attempt in range(2):
                self._request_id += 1
                request_id = self._request_id
                request = {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params or [],
                }
                try:
                    connection = self._connect()
                    connection.send(json.dumps(request, separators=(",", ":")))
                    while True:
                        response = json.loads(connection.recv())
                        if response.get("id") != request_id:
                            continue
                        if response.get("error"):
                            error = response["error"]
                            message = (
                                error.get("message", "unknown RPC error")
                                if isinstance(error, dict)
                                else str(error)
                            )
                            raise WssRpcError(f"{method} failed: {message}")
                        return response.get("result")
                except WssRpcError:
                    raise
                except (
                    OSError,
                    TimeoutError,
                    ValueError,
                    websocket.WebSocketException,
                ) as exc:
                    last_error = exc
                    if self._socket is not None:
                        try:
                            self._socket.close()
                        finally:
                            self._socket = None
                    if attempt == 0:
                        continue
            raise WssRpcError(
                f"{method} transport failed: {last_error}"
            ) from last_error

    def chain_id(self) -> int:
        return int(self.call("eth_chainId"), 16)

    def block_number(self) -> int:
        return int(self.call("eth_blockNumber"), 16)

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

    def eth_call(self, transaction: dict[str, Any], block: str = "latest") -> str:
        return str(self.call("eth_call", [transaction, block]))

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
