from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable, TypeVar
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .wss_rpc import WssRpcError


class HttpRpcError(WssRpcError):
    pass


class HttpRpcTransportError(HttpRpcError):
    """The configured endpoint could not return a usable HTTP response."""


class HttpRpcProtocolError(HttpRpcError):
    """The endpoint returned a malformed or mismatched JSON-RPC response."""


class HttpRpcMethodError(HttpRpcError):
    """The endpoint returned a JSON-RPC error for a valid request."""

    def __init__(self, method: str, code: int | None, message: str) -> None:
        self.method = method
        self.code = code
        self.rpc_message = message
        super().__init__(f"{method} failed: {message}")


class HttpRpcFailoverError(HttpRpcError):
    """Both the primary and official fallback RPC failed."""


_T = TypeVar("_T")


def hex_quantity(value: int) -> str:
    if value < 0:
        raise ValueError("RPC quantities cannot be negative")
    return hex(value)


class HttpRpcClient:
    """Small stateless JSON-RPC client for explicit HTTP-only operations."""

    def __init__(self, url: str, timeout: float = 20, retries: int = 2) -> None:
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError("Robinhood RPC URL must use http:// or https://")
        self.url = url
        self.timeout = timeout
        self.retries = max(0, retries)
        self._request_id = 0
        self._request_id_lock = threading.Lock()

    def close(self) -> None:
        return None

    def _post(self, payload: bytes) -> Any:
        last_detail = "unknown transport error"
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
            except HTTPError as exc:
                last_detail = f"HTTP {exc.code}"
                if attempt < self.retries:
                    time.sleep(0.5 * (attempt + 1))
            except (URLError, OSError, TimeoutError, ValueError) as exc:
                last_detail = type(exc).__name__
                if attempt < self.retries:
                    time.sleep(0.5 * (attempt + 1))
        raise HttpRpcTransportError(
            f"HTTP RPC transport failed ({last_detail})"
        ) from None

    @staticmethod
    def _result(method: str, value: Any) -> Any:
        if value.get("error"):
            error = value["error"]
            if isinstance(error, dict):
                raw_code = error.get("code")
                code = raw_code if isinstance(raw_code, int) else None
                message = str(error.get("message", "unknown RPC error"))
            else:
                code = None
                message = str(error)
            raise HttpRpcMethodError(method, code, message[:300])
        return value.get("result")

    def _next_request_ids(self, count: int = 1) -> list[int]:
        with self._request_id_lock:
            first = self._request_id + 1
            self._request_id += count
            return list(range(first, first + count))

    def call(self, method: str, params: list[Any] | None = None) -> Any:
        request_id = self._next_request_ids()[0]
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
            raise HttpRpcProtocolError(
                f"{method} returned a mismatched request id"
            )
        return self._result(method, value)

    def batch_call(
        self,
        calls: list[tuple[str, list[Any]]],
    ) -> list[Any]:
        if not calls:
            return []
        requests: list[dict[str, Any]] = []
        methods: dict[int, str] = {}
        order = self._next_request_ids(len(calls))
        for request_id, (method, params) in zip(order, calls, strict=True):
            methods[request_id] = method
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
            raise HttpRpcProtocolError(
                "batch request returned a non-list response"
            )
        responses = {
            int(item.get("id")): item
            for item in value
            if isinstance(item, dict) and item.get("id") is not None
        }
        if set(responses) != set(order):
            raise HttpRpcProtocolError(
                "batch request returned mismatched request ids"
            )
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


class StickyRpcFailoverClient:
    """One-way primary-to-fallback JSON-RPC routing for a live campaign."""

    _AVAILABILITY_CODES = frozenset({-32601, -32005, 429})
    _AVAILABILITY_MARKERS = (
        "method not found",
        "method unavailable",
        "rate limit",
        "too many request",
        "temporarily unavailable",
        "service unavailable",
        "upstream unavailable",
        "backend unavailable",
        "upstream timeout",
        "backend timeout",
        "gateway timeout",
        "request timed out",
    )

    def __init__(
        self,
        primary: HttpRpcClient,
        fallback: HttpRpcClient,
        *,
        primary_label: str = "drpc",
        fallback_label: str = "official_public",
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._primary_label = primary_label
        self._fallback_label = fallback_label
        self._state_lock = threading.Lock()
        self._fallback_active = False
        self._generation = 0
        self._failovers = 0

    @classmethod
    def _should_failover(cls, error: Exception) -> bool:
        if isinstance(error, (HttpRpcTransportError, HttpRpcProtocolError)):
            return True
        if not isinstance(error, HttpRpcMethodError):
            return False
        if error.code in cls._AVAILABILITY_CODES:
            return True
        message = error.rpc_message.casefold()
        return any(marker in message for marker in cls._AVAILABILITY_MARKERS)

    @staticmethod
    def _safe_failure_summary(error: Exception) -> str:
        if isinstance(error, HttpRpcMethodError):
            code = error.code if error.code is not None else "unknown"
            return f"JSON-RPC error {code}"
        if isinstance(error, HttpRpcTransportError):
            return "transport error"
        if isinstance(error, HttpRpcProtocolError):
            return "protocol error"
        return type(error).__name__

    def _activate_fallback(self) -> None:
        with self._state_lock:
            if not self._fallback_active:
                self._fallback_active = True
                self._generation += 1
                self._failovers += 1

    def _route_snapshot(self) -> tuple[bool, int]:
        with self._state_lock:
            return self._fallback_active, self._generation

    def _execute(
        self,
        operation: Callable[[HttpRpcClient], _T],
        *,
        replay_primary_success_after_switch: bool = True,
    ) -> _T:
        fallback_active, generation = self._route_snapshot()
        if fallback_active:
            return operation(self._fallback)
        try:
            result = operation(self._primary)
        except Exception as exc:
            if not self._should_failover(exc):
                raise
            fallback_active, current_generation = self._route_snapshot()
            if not (fallback_active and current_generation != generation):
                self._activate_fallback()
            try:
                return operation(self._fallback)
            except Exception as fallback_error:
                primary_summary = self._safe_failure_summary(exc)
                fallback_summary = self._safe_failure_summary(fallback_error)
                raise HttpRpcFailoverError(
                    "primary RPC failed "
                    f"({primary_summary}); official public RPC failed "
                    f"({fallback_summary})"
                ) from None
        fallback_active, current_generation = self._route_snapshot()
        if (
            replay_primary_success_after_switch
            and fallback_active
            and current_generation != generation
        ):
            return operation(self._fallback)
        return result

    def route_status(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "active": (
                    self._fallback_label
                    if self._fallback_active
                    else self._primary_label
                ),
                "failovers": self._failovers,
            }

    def call(self, method: str, params: list[Any] | None = None) -> Any:
        return self._execute(
            lambda client: client.call(method, params),
            replay_primary_success_after_switch=method != "eth_sendRawTransaction",
        )

    def batch_call(
        self,
        calls: list[tuple[str, list[Any]]],
    ) -> list[Any]:
        return self._execute(lambda client: client.batch_call(calls))

    def send_raw_transaction(self, raw_transaction: bytes | str) -> str:
        return str(
            self._execute(
                lambda client: client.send_raw_transaction(raw_transaction),
                replay_primary_success_after_switch=False,
            )
        )

    def close(self) -> None:
        self._primary.close()
        self._fallback.close()
