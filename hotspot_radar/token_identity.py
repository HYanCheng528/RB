from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Protocol

from .http import HttpClient, SourceError
from .http_rpc import HttpRpcClient, HttpRpcError


ERC20_NAME_SELECTOR = "0x06fdde03"
ERC20_SYMBOL_SELECTOR = "0x95d89b41"


@dataclass(frozen=True)
class TokenIdentity:
    name: str
    symbol: str
    image_url: str = ""


class TokenIdentityResolver(Protocol):
    def resolve(self, address: str) -> TokenIdentity | None: ...


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").strip().split())[:limit]


def _image_url(payload: dict[str, Any]) -> str:
    metadata = payload.get("metadata")
    nested = metadata if isinstance(metadata, dict) else {}
    for value in (
        payload.get("icon_url"),
        payload.get("image_url"),
        payload.get("image"),
        nested.get("icon_url"),
        nested.get("image_url"),
        nested.get("image"),
    ):
        url = str(value or "").strip()
        if url.startswith(("https://", "http://")):
            return url
    return ""


def decode_abi_text(value: Any) -> str:
    raw = str(value or "")
    if not raw.startswith("0x"):
        return ""
    try:
        payload = bytes.fromhex(raw[2:])
    except ValueError:
        return ""
    if not payload:
        return ""

    data = payload
    if len(payload) >= 64:
        offset = int.from_bytes(payload[:32], "big")
        if offset + 32 <= len(payload):
            length = int.from_bytes(payload[offset : offset + 32], "big")
            start = offset + 32
            if 0 <= length <= len(payload) - start:
                data = payload[start : start + length]
    elif len(payload) == 32:
        data = payload.rstrip(b"\x00")

    try:
        decoded = data.decode("utf-8").strip("\x00 \t\r\n")
    except UnicodeDecodeError:
        return ""
    if not decoded or any(ord(character) < 32 for character in decoded):
        return ""
    return decoded


class OnchainTokenIdentityResolver:
    """Resolve immutable token identity without using the transaction RPC."""

    def __init__(
        self,
        *,
        blockscout_url: str = "",
        rpc_url: str = "",
        timeout: int = 3,
        http_client: HttpClient | None = None,
        rpc_client: HttpRpcClient | None = None,
        negative_cache_seconds: float = 5.0,
    ) -> None:
        self.blockscout_url = blockscout_url.rstrip("/")
        self.http = http_client or HttpClient(timeout=timeout, retries=0)
        self.rpc = rpc_client or (
            HttpRpcClient(rpc_url, timeout=timeout, retries=0) if rpc_url else None
        )
        self.negative_cache_seconds = max(0.0, negative_cache_seconds)
        self._identities: dict[str, TokenIdentity] = {}
        self._negative_until: dict[str, float] = {}
        self._cache_lock = threading.Lock()

    @staticmethod
    def _valid_address(address: str) -> bool:
        value = address.strip()
        return (
            len(value) == 42
            and value.startswith("0x")
            and all(character in "0123456789abcdefABCDEF" for character in value[2:])
        )

    def _blockscout(self, address: str) -> TokenIdentity | None:
        if not self.blockscout_url:
            return None
        try:
            payload = self.http.json(
                f"{self.blockscout_url}/api/v2/tokens/{address}"
            )
        except SourceError:
            return None
        if not isinstance(payload, dict):
            return None
        name = _text(payload.get("name"), 48)
        symbol = _text(payload.get("symbol"), 16).lstrip("$")
        if not name or not symbol:
            return None
        return TokenIdentity(name=name, symbol=symbol, image_url=_image_url(payload))

    def _rpc(self, address: str) -> TokenIdentity | None:
        if self.rpc is None:
            return None
        try:
            name_raw, symbol_raw = self.rpc.batch_call(
                [
                    ("eth_call", [{"to": address, "data": ERC20_NAME_SELECTOR}, "latest"]),
                    ("eth_call", [{"to": address, "data": ERC20_SYMBOL_SELECTOR}, "latest"]),
                ]
            )
        except (HttpRpcError, ValueError, TypeError):
            return None
        name = _text(decode_abi_text(name_raw), 48)
        symbol = _text(decode_abi_text(symbol_raw), 16).lstrip("$")
        if not name or not symbol:
            return None
        return TokenIdentity(name=name, symbol=symbol)

    def resolve(self, address: str) -> TokenIdentity | None:
        if not self._valid_address(address):
            return None
        normalized = "0x" + address[2:].lower()
        now = time.monotonic()
        with self._cache_lock:
            if normalized in self._identities:
                return self._identities[normalized]
            if self._negative_until.get(normalized, 0.0) > now:
                return None

        identity = self._blockscout(normalized) or self._rpc(normalized)
        with self._cache_lock:
            if identity:
                self._identities[normalized] = identity
                self._negative_until.pop(normalized, None)
                if len(self._identities) > 2_048:
                    self._identities.pop(next(iter(self._identities)))
            else:
                self._negative_until[normalized] = (
                    now + self.negative_cache_seconds
                )
                if len(self._negative_until) > 2_048:
                    self._negative_until.pop(next(iter(self._negative_until)))
        return identity
