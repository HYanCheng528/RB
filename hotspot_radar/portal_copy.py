from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from eth_abi import decode
import websocket

from .http_rpc import HttpRpcClient
from .models import Candidate, SocialPost
from .wss_rpc import WssRpcError


TOKEN_CREATED_TOPIC = (
    "0x504e7f360b2e5fe33cbaaae4c593bc55305328341bf79009e43e0e3b7f699603"
)
TOKEN_CREATED_TYPES = (
    "uint256",
    "address",
    "uint256",
    "address",
    "string",
    "string",
    "string",
)


class BlockscoutError(RuntimeError):
    pass


class BlockscoutClient:
    """Read Portal creation logs without consuming an RPC provider quota."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: int = 12,
        retries: int = 1,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retries = max(0, retries)

    def _get(self, path: str, params: dict[str, Any]) -> Any:
        query = urlencode(params)
        url = f"{self.base_url}{path}?{query}"
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            request = Request(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "RobinhoodHotspotRadar/0.1",
                },
            )
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except (HTTPError, URLError, OSError, TimeoutError, ValueError) as exc:
                last_error = exc
                if attempt < self.retries:
                    time.sleep(0.5 * (attempt + 1))
        raise BlockscoutError(
            f"Blockscout request failed: {last_error}"
        ) from last_error

    def latest_block(self) -> int:
        value = self._get("/api/v2/blocks", {"type": "block"})
        items = value.get("items", []) if isinstance(value, dict) else []
        if not items:
            raise BlockscoutError("Blockscout returned no latest block")
        try:
            return int(items[0]["height"])
        except (KeyError, TypeError, ValueError) as exc:
            raise BlockscoutError(
                "Blockscout returned an invalid latest block"
            ) from exc

    def token_created_logs(
        self,
        *,
        portal_address: str,
        from_block: int,
    ) -> list[dict[str, Any]]:
        value = self._get(
            "/api",
            {
                "module": "logs",
                "action": "getLogs",
                "fromBlock": max(0, int(from_block)),
                "toBlock": "latest",
                "address": portal_address,
                "topic0": TOKEN_CREATED_TOPIC,
            },
        )
        if not isinstance(value, dict):
            raise BlockscoutError("Blockscout logs returned a non-object")
        result = value.get("result")
        if isinstance(result, list):
            return [dict(item) for item in result if isinstance(item, dict)]
        message = str(value.get("message", ""))
        if message.lower() == "no logs found":
            return []
        raise BlockscoutError(
            f"Blockscout logs failed: {message or result or 'unknown error'}"
        )

    def close(self) -> None:
        return None


class PortalWssSubscriber:
    """Dedicated filtered-log subscription; it never shares a socket with RPC calls."""

    def __init__(
        self,
        url: str,
        *,
        portal_address: str,
        chain_id: int,
        timeout: int = 12,
        topic: str = TOKEN_CREATED_TOPIC,
        source_name: str = "Portal copy",
    ) -> None:
        if not url.lower().startswith(("ws://", "wss://")):
            raise ValueError(f"{source_name} WSS URL must use ws:// or wss://")
        if not topic.startswith("0x") or len(topic) != 66:
            raise ValueError(f"{source_name} WSS topic must be a 32-byte hash")
        self.url = url
        self.portal_address = portal_address.lower()
        self.chain_id = int(chain_id)
        self.timeout = max(1, int(timeout))
        self.topic = topic.lower()
        self.source_name = source_name
        self._state_lock = threading.Lock()
        self._socket: websocket.WebSocket | None = None
        self._request_id = 0
        self._subscription_id = ""
        self._head = 0
        self._pending: deque[dict[str, Any]] = deque()

    @property
    def connected(self) -> bool:
        with self._state_lock:
            connection = self._socket
        return bool(connection is not None and connection.connected)

    @property
    def subscription_id(self) -> str:
        with self._state_lock:
            return self._subscription_id

    def _next_request_id(self) -> int:
        with self._state_lock:
            self._request_id += 1
            return self._request_id

    @staticmethod
    def _notification_result(message: dict[str, Any]) -> dict[str, Any] | None:
        if message.get("method") != "eth_subscription":
            return None
        params = message.get("params")
        if not isinstance(params, dict):
            return None
        result = params.get("result")
        return dict(result) if isinstance(result, dict) else None

    def _request(
        self,
        connection: websocket.WebSocket,
        method: str,
        params: list[Any] | None = None,
        *,
        pending: deque[dict[str, Any]] | None = None,
    ) -> Any:
        request_id = self._next_request_id()
        connection.send(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params or [],
                },
                separators=(",", ":"),
            )
        )
        while True:
            message = json.loads(connection.recv())
            if not isinstance(message, dict):
                continue
            if message.get("id") == request_id:
                if message.get("error"):
                    error = message["error"]
                    detail = (
                        error.get("message", "unknown RPC error")
                        if isinstance(error, dict)
                        else str(error)
                    )
                    raise WssRpcError(f"{method} failed: {detail}")
                return message.get("result")
            notification = self._notification_result(message)
            if notification is not None and pending is not None:
                pending.append(notification)

    def _open(self) -> websocket.WebSocket:
        return websocket.create_connection(
            self.url,
            timeout=self.timeout,
            enable_multithread=True,
        )

    def _validate(
        self,
        connection: websocket.WebSocket,
        *,
        pending: deque[dict[str, Any]] | None = None,
    ) -> None:
        actual_chain = int(
            str(self._request(connection, "eth_chainId", pending=pending)),
            16,
        )
        if actual_chain != self.chain_id:
            raise WssRpcError(
                f"{self.source_name} WSS chain id is {actual_chain}, "
                f"expected {self.chain_id}"
            )
        code = str(
            self._request(
                connection,
                "eth_getCode",
                [self.portal_address, "latest"],
                pending=pending,
            )
            or "0x"
        )
        if code in {"", "0x", "0x0"}:
            raise WssRpcError(f"{self.source_name} contract has no code")

    def preflight(self) -> int:
        connection: websocket.WebSocket | None = None
        try:
            connection = self._open()
            pending: deque[dict[str, Any]] = deque()
            self._validate(connection, pending=pending)
            subscription_id = str(
                self._request(
                    connection,
                    "eth_subscribe",
                    [
                        "logs",
                        {
                            "address": self.portal_address,
                            "topics": [self.topic],
                        },
                    ],
                    pending=pending,
                )
                or ""
            )
            if not subscription_id:
                raise WssRpcError(
                    f"{self.source_name} WSS returned no subscription id"
                )
            head = int(
                str(
                    self._request(
                        connection,
                        "eth_blockNumber",
                        pending=pending,
                    )
                ),
                16,
            )
            self._request(
                connection,
                "eth_unsubscribe",
                [subscription_id],
                pending=pending,
            )
            return head
        except WssRpcError:
            raise
        except (
            OSError,
            TimeoutError,
            ValueError,
            websocket.WebSocketException,
        ) as exc:
            raise WssRpcError(
                f"{self.source_name} WSS preflight failed: {exc}"
            ) from exc
        finally:
            if connection is not None:
                try:
                    connection.close()
                except (OSError, websocket.WebSocketException):
                    pass

    def connect(self) -> int:
        if self.connected:
            with self._state_lock:
                return self._head
        connection: websocket.WebSocket | None = None
        pending: deque[dict[str, Any]] = deque()
        try:
            connection = self._open()
            with self._state_lock:
                self._socket = connection
            self._validate(connection, pending=pending)
            subscription_id = str(
                self._request(
                    connection,
                    "eth_subscribe",
                    [
                        "logs",
                        {
                            "address": self.portal_address,
                            "topics": [self.topic],
                        },
                    ],
                    pending=pending,
                )
                or ""
            )
            if not subscription_id:
                raise WssRpcError(
                    f"{self.source_name} WSS returned no subscription id"
                )
            head = int(
                str(
                    self._request(
                        connection,
                        "eth_blockNumber",
                        pending=pending,
                    )
                ),
                16,
            )
            with self._state_lock:
                if self._socket is not connection:
                    raise WssRpcError(
                        f"{self.source_name} WSS connection was interrupted"
                    )
                self._subscription_id = subscription_id
                self._head = head
                self._pending.extend(pending)
            return head
        except WssRpcError:
            self.disconnect()
            raise
        except (
            OSError,
            TimeoutError,
            ValueError,
            websocket.WebSocketException,
        ) as exc:
            self.disconnect()
            raise WssRpcError(
                f"{self.source_name} WSS connect failed: {exc}"
            ) from exc

    def receive(self, *, timeout: float = 1.0) -> dict[str, Any] | None:
        with self._state_lock:
            if self._pending:
                return self._pending.popleft()
            connection = self._socket
            subscription_id = self._subscription_id
        if connection is None or not connection.connected or not subscription_id:
            raise WssRpcError(f"{self.source_name} WSS is not connected")

        deadline = time.monotonic() + max(0.05, float(timeout))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                connection.settimeout(remaining)
                message = json.loads(connection.recv())
            except websocket.WebSocketTimeoutException:
                return None
            except (
                OSError,
                TimeoutError,
                ValueError,
                websocket.WebSocketException,
            ) as exc:
                raise WssRpcError(
                    f"{self.source_name} WSS receive failed: {exc}"
                ) from exc
            if not isinstance(message, dict):
                continue
            params = message.get("params")
            if not isinstance(params, dict):
                continue
            if str(params.get("subscription", "")) != subscription_id:
                continue
            result = params.get("result")
            if isinstance(result, dict):
                return dict(result)

    def disconnect(self) -> None:
        with self._state_lock:
            connection = self._socket
            self._socket = None
            self._subscription_id = ""
            self._pending.clear()
        if connection is not None:
            try:
                connection.close()
            except (OSError, websocket.WebSocketException):
                pass

    def close(self) -> None:
        self.disconnect()


@dataclass(frozen=True)
class PortalCreation:
    tx_hash: str
    block_number: int
    log_index: int
    timestamp: int
    creator: str
    token: str
    name: str
    symbol: str
    metadata_cid: str


def decode_token_created(row: dict[str, Any]) -> PortalCreation:
    data = str(row.get("data", ""))
    if not data.startswith("0x"):
        raise ValueError("TokenCreated log has no data")
    values = decode(TOKEN_CREATED_TYPES, bytes.fromhex(data[2:]))
    return PortalCreation(
        tx_hash=str(row.get("transactionHash", "")).lower(),
        block_number=int(str(row.get("blockNumber", "0x0")), 16),
        log_index=int(str(row.get("logIndex", "0x0")), 16),
        timestamp=int(values[0]),
        creator=str(values[1]).lower(),
        token=str(values[3]).lower(),
        name=str(values[4]).strip(),
        symbol=str(values[5]).strip(),
        metadata_cid=str(values[6]).strip(),
    )


def candidate_from_creation(
    creation: PortalCreation,
    *,
    fetched_at: int,
) -> Candidate:
    canonical_id = f"portal-8888:{creation.token.lower()}"
    source_url = (
        "https://robinhoodchain.blockscout.com/token/"
        f"{creation.token}"
    )
    post = SocialPost(
        post_id=canonical_id,
        author="flap_portal",
        text=(
            f"Flap standard token {creation.name} "
            f"(${creation.symbol}) created at {creation.token}"
        ),
        created_at=creation.timestamp,
        fetched_at=fetched_at,
        url=source_url,
        source_kind="portal",
        source_channel="portal_copy",
        event_type="token_created",
        token_address=creation.token,
        creator_address=creation.creator,
        tx_hash=creation.tx_hash,
    )
    variant = {
        "index": 1,
        "name": creation.name[:64],
        "symbol": creation.symbol[:16],
        "treatment": "portal_exact_cid_copy",
        "image_strategy": "reuse_source_metadata",
        "delay_seconds": 0,
        "wave": 1,
        "wallet_position": 1,
        "heat_gate": "",
    }
    return Candidate(
        candidate_id=hashlib.sha256(canonical_id.encode("ascii")).hexdigest()[:20],
        title=f"8888 copy: {creation.name}"[:96],
        terms=(creation.name, creation.symbol, "8888"),
        state="ready",
        reasons=("portal_copy_8888",),
        source_posts=(post,),
        first_seen_at=fetched_at,
        last_seen_at=fetched_at,
        suggested_name=creation.name[:64],
        suggested_symbol=creation.symbol[:16],
        category="portal_copy",
        description=(
            "Exact metadata copy of a newly created Flap standard token. "
            f"Source token: {creation.token}"
        ),
        image_strategy="reuse_source_metadata",
        auto_action="launch",
        canonical_post_id=canonical_id,
        source_metadata_cid=creation.metadata_cid,
        source_token_address=creation.token,
        source_tx_hash=creation.tx_hash,
        variant_plan=(variant,),
        variant_policy={
            "profile": "portal_8888_exact_single",
            "wallet_count": 1,
            "cadence_seconds": [0],
            "variant_count": 1,
            "heat_gated_count": 0,
        },
    )


class PortalCopyMonitor:
    """Subscribe to fresh Portal events, with HTTP used only for gap recovery."""

    def __init__(
        self,
        *,
        wss_url: str = "",
        blockscout_url: str = "",
        rpc_url: str = "",
        portal_address: str,
        chain_id: int,
        cursor_block: int = 0,
        max_age_seconds: int = 120,
        max_backfill_blocks: int = 600,
        excluded_creators: Iterable[str] = (),
        timeout: int = 12,
        subscriber: Any | None = None,
        blockscout: Any | None = None,
        rpc: Any | None = None,
    ) -> None:
        self.wss_url = wss_url.strip()
        self.blockscout_url = blockscout_url.strip().rstrip("/")
        self.rpc_url = rpc_url.strip()
        self.portal_address = portal_address.lower()
        self.chain_id = int(chain_id)
        self.cursor_block = max(0, int(cursor_block))
        self.max_age_seconds = max(1, int(max_age_seconds))
        self.max_backfill_blocks = max(1, int(max_backfill_blocks))
        self.excluded_creators = {
            str(value).lower() for value in excluded_creators if str(value)
        }
        self.subscriber = subscriber or (
            PortalWssSubscriber(
                self.wss_url,
                portal_address=self.portal_address,
                chain_id=self.chain_id,
                timeout=timeout,
            )
            if self.wss_url
            else None
        )
        self.blockscout = blockscout or (
            BlockscoutClient(self.blockscout_url, timeout=timeout, retries=1)
            if self.blockscout_url
            else None
        )
        self.rpc = rpc or (
            HttpRpcClient(self.rpc_url, timeout=timeout, retries=1)
            if self.rpc_url
            else None
        )
        self.initialized = self.cursor_block > 0
        self.last_poll_at = 0
        self.last_event_at = 0
        self.events_seen = 0
        self.events_accepted = 0
        self.decode_errors = 0
        self.blockscout_errors = 0
        self.rpc_fallbacks = 0
        self.gap_fills = 0
        self.wss_connections = 0
        self.wss_reconnects = 0
        self.wss_timeouts = 0
        self.last_message_at = 0
        self.last_delivery_lag_seconds: int | None = None
        self.last_error = ""
        self._preflight_complete = False
        self._preflight_head = 0
        self._blockscout_cursor_checked = False
        self._wss_ever_connected = False
        self._seen_event_keys: set[tuple[str, int]] = set()
        self._seen_event_order: deque[tuple[str, int]] = deque()
        self._transport = (
            "wss_disconnected"
            if self.subscriber
            else ("blockscout_http" if self.blockscout else "public_http_poll")
        )

    @property
    def uses_wss(self) -> bool:
        return self.subscriber is not None

    @property
    def configured(self) -> bool:
        return bool(
            (self.subscriber or self.blockscout or self.rpc)
            and self.portal_address
        )

    def preflight(self) -> dict[str, Any]:
        if not self.configured:
            raise ValueError("Portal copy source is not configured")
        if not self._preflight_complete:
            if self.subscriber:
                self._preflight_head = int(self.subscriber.preflight())
                self._transport = "wss_disconnected"
            elif self.blockscout:
                try:
                    self._preflight_head = self.blockscout.latest_block()
                    self._transport = "blockscout_http"
                except (BlockscoutError, HTTPError, URLError, OSError, TimeoutError) as exc:
                    self.blockscout_errors += 1
                    self.rpc_fallbacks += 1
                    self.last_error = str(exc)
                    self._transport = "public_rpc_fallback"
                    self._preflight_rpc()
            else:
                self._preflight_rpc()
            self._preflight_complete = True
        return {
            "chain_id": self.chain_id,
            "portal": self.portal_address,
            "cursor_block": self.cursor_block,
            "transport": "wss_subscription" if self.uses_wss else self._transport,
        }

    def _preflight_rpc(self) -> None:
        if self.rpc is None:
            raise ValueError("Portal copy public RPC fallback is not configured")
        chain_raw, code = self.rpc.batch_call(
            [
                ("eth_chainId", []),
                ("eth_getCode", [self.portal_address, "latest"]),
            ]
        )
        actual_chain = int(str(chain_raw), 16)
        if actual_chain != self.chain_id:
            raise ValueError(
                f"Portal copy RPC chain id is {actual_chain}, expected {self.chain_id}"
            )
        if str(code) in {"", "0x", "0x0"}:
            raise ValueError("Portal copy contract has no code")

    def _rpc_logs(self) -> tuple[int, list[dict[str, Any]]]:
        if self.rpc is None:
            raise ValueError("Portal copy public RPC fallback is not configured")
        self._preflight_rpc()
        latest = int(str(self.rpc.call("eth_blockNumber")), 16)
        if self.cursor_block <= 0:
            return latest, []
        from_block = max(
            self.cursor_block + 1,
            latest - self.max_backfill_blocks + 1,
        )
        if from_block > latest:
            return latest, []
        raw_logs = self.rpc.call(
            "eth_getLogs",
            [
                {
                    "address": self.portal_address,
                    "fromBlock": hex(from_block),
                    "toBlock": hex(latest),
                    "topics": [TOKEN_CREATED_TOPIC],
                }
            ],
        )
        if not isinstance(raw_logs, list):
            raise ValueError("Portal eth_getLogs returned a non-list result")
        return latest, [dict(item) for item in raw_logs if isinstance(item, dict)]

    def _read_logs(self) -> tuple[int, list[dict[str, Any]]]:
        if self.blockscout is None:
            return self._rpc_logs()
        try:
            if not self._blockscout_cursor_checked:
                latest = self._preflight_head or self.blockscout.latest_block()
                self._blockscout_cursor_checked = True
                if self.cursor_block <= 0:
                    return latest, []
                self.cursor_block = max(
                    self.cursor_block,
                    latest - self.max_backfill_blocks,
                )
            raw_logs = self.blockscout.token_created_logs(
                portal_address=self.portal_address,
                from_block=self.cursor_block + 1,
            )
            latest = max(
                [self.cursor_block]
                + [
                    int(str(item.get("blockNumber", "0x0")), 16)
                    for item in raw_logs
                ]
            )
            self._transport = "blockscout_http"
            return latest, raw_logs
        except (BlockscoutError, HTTPError, URLError, OSError, TimeoutError) as exc:
            self.blockscout_errors += 1
            self.last_error = str(exc)
            self.rpc_fallbacks += 1
            self._transport = "public_rpc_fallback"
            return self._rpc_logs()

    def _gap_logs(
        self,
        *,
        from_block: int,
        head_hint: int,
    ) -> tuple[int, list[dict[str, Any]]]:
        if self.blockscout is not None:
            try:
                latest = max(int(head_hint), self.blockscout.latest_block())
                bounded_from = max(
                    0,
                    int(from_block),
                    latest - self.max_backfill_blocks + 1,
                )
                raw_logs = self.blockscout.token_created_logs(
                    portal_address=self.portal_address,
                    from_block=bounded_from,
                )
                latest = max(
                    [latest]
                    + [
                        int(str(item.get("blockNumber", "0x0")), 16)
                        for item in raw_logs
                    ]
                )
                self.gap_fills += 1
                return latest, raw_logs
            except (
                BlockscoutError,
                HTTPError,
                URLError,
                OSError,
                TimeoutError,
            ) as exc:
                self.blockscout_errors += 1
                self.last_error = str(exc)
                self.rpc_fallbacks += 1

        if self.rpc is None:
            raise WssRpcError(
                "Portal copy reconnect gap cannot be filled: no HTTP source"
            )
        try:
            self._preflight_rpc()
            latest = max(
                int(head_hint),
                int(str(self.rpc.call("eth_blockNumber")), 16),
            )
            bounded_from = max(
                0,
                int(from_block),
                latest - self.max_backfill_blocks + 1,
            )
            if bounded_from > latest:
                return latest, []
            raw_logs = self.rpc.call(
                "eth_getLogs",
                [
                    {
                        "address": self.portal_address,
                        "fromBlock": hex(bounded_from),
                        "toBlock": hex(latest),
                        "topics": [TOKEN_CREATED_TOPIC],
                    }
                ],
            )
            if not isinstance(raw_logs, list):
                raise ValueError("Portal gap eth_getLogs returned a non-list result")
            self.gap_fills += 1
            return latest, [
                dict(item) for item in raw_logs if isinstance(item, dict)
            ]
        except (OSError, TimeoutError, ValueError) as exc:
            raise WssRpcError(
                f"Portal copy reconnect gap fill failed: {exc}"
            ) from exc

    def _read_wss(self) -> tuple[int, list[dict[str, Any]]]:
        if self.subscriber is None:
            raise WssRpcError("Portal copy WSS subscriber is not configured")
        if not bool(getattr(self.subscriber, "connected", False)):
            reconnecting = self._wss_ever_connected
            try:
                head = int(self.subscriber.connect())
                self.wss_connections += 1
                if reconnecting:
                    self.wss_reconnects += 1
                self._wss_ever_connected = True
                self._transport = "wss_subscription"
                if self.cursor_block <= 0:
                    return head, []
                needs_gap = head > self.cursor_block or reconnecting
                if needs_gap:
                    from_block = (
                        self.cursor_block
                        if reconnecting
                        else self.cursor_block + 1
                    )
                    latest, raw_logs = self._gap_logs(
                        from_block=from_block,
                        head_hint=head,
                    )
                    self._transport = "wss_subscription"
                    return latest, raw_logs
            except WssRpcError:
                self.subscriber.disconnect()
                self._transport = "wss_reconnecting"
                raise

        try:
            row = self.subscriber.receive(timeout=1.0)
        except WssRpcError:
            self.subscriber.disconnect()
            self._transport = "wss_reconnecting"
            raise
        if row is None:
            self.wss_timeouts += 1
            return self.cursor_block, []
        self.last_message_at = int(time.time())
        block_number = int(str(row.get("blockNumber", "0x0")), 16)
        return max(self.cursor_block, block_number), [dict(row)]

    def _remember_event(self, creation: PortalCreation) -> bool:
        key = (creation.tx_hash, creation.log_index)
        if key in self._seen_event_keys:
            return False
        if len(self._seen_event_order) >= 4096:
            oldest = self._seen_event_order.popleft()
            self._seen_event_keys.discard(oldest)
        self._seen_event_order.append(key)
        self._seen_event_keys.add(key)
        return True

    def poll(self, *, now: int | None = None) -> list[PortalCreation]:
        self.preflight()
        observed_at = int(now or time.time())
        latest, raw_logs = (
            self._read_wss() if self.uses_wss else self._read_logs()
        )
        self.last_poll_at = observed_at
        if self.cursor_block <= 0:
            self.cursor_block = latest
            self.initialized = True
            self.last_error = ""
            return []
        if self.cursor_block > latest:
            self.cursor_block = latest
            return []
        self.cursor_block = latest
        self.events_seen += len(raw_logs)
        accepted: list[PortalCreation] = []
        seen_tokens: set[str] = set()
        for row in raw_logs:
            if bool(row.get("removed", False)):
                continue
            try:
                creation = decode_token_created(dict(row))
            except (TypeError, ValueError):
                self.decode_errors += 1
                continue
            if not self._remember_event(creation):
                continue
            age = observed_at - creation.timestamp
            if not creation.token.endswith("8888"):
                continue
            if creation.creator in self.excluded_creators:
                continue
            if not creation.name or not creation.symbol or not creation.metadata_cid:
                continue
            if age < -5 or age > self.max_age_seconds:
                continue
            if creation.token in seen_tokens:
                continue
            seen_tokens.add(creation.token)
            accepted.append(creation)
        accepted.sort(key=lambda item: (item.block_number, item.log_index))
        self.events_accepted += len(accepted)
        if accepted:
            self.last_event_at = max(item.timestamp for item in accepted)
            self.last_delivery_lag_seconds = max(
                0,
                observed_at - max(item.timestamp for item in accepted),
            )
        self.last_error = ""
        return accepted

    def state(self, *, enabled: bool, thread_alive: bool) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "enabled": bool(enabled),
            "thread_alive": bool(thread_alive),
            "transport": self._transport,
            "wss_primary": self.uses_wss,
            "wss_connected": bool(
                self.subscriber
                and getattr(self.subscriber, "connected", False)
            ),
            "wss_connections": self.wss_connections,
            "wss_reconnects": self.wss_reconnects,
            "wss_timeouts": self.wss_timeouts,
            "gap_fills": self.gap_fills,
            "cursor_block": self.cursor_block,
            "initialized": self.initialized,
            "last_poll_at": self.last_poll_at,
            "last_message_at": self.last_message_at,
            "last_event_at": self.last_event_at,
            "last_delivery_lag_seconds": self.last_delivery_lag_seconds,
            "events_seen": self.events_seen,
            "events_accepted": self.events_accepted,
            "decode_errors": self.decode_errors,
            "blockscout_errors": self.blockscout_errors,
            "rpc_fallbacks": self.rpc_fallbacks,
            "last_error": self.last_error,
            "max_age_seconds": self.max_age_seconds,
        }

    def disconnect(self) -> None:
        if self.subscriber is not None:
            self.subscriber.disconnect()
            self._transport = "wss_disconnected"

    def close(self) -> None:
        self.disconnect()
        if self.blockscout is not None:
            self.blockscout.close()
        if self.rpc is not None:
            self.rpc.close()
