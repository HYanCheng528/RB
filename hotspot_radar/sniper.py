from __future__ import annotations

import http.client
import json
import queue
import re
import socket
import ssl
import threading
import time
from dataclasses import asdict, dataclass, replace
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

import websocket
from eth_abi import decode, encode
from eth_abi.exceptions import DecodingError
from eth_account import Account
from eth_utils import keccak, to_checksum_address

from .http_rpc import HttpRpcClient, HttpRpcError
from .models import SocialPost
from .noxa_sniper import (
    NOXA_DISABLED_FACTORY_ADDRESS,
    NOXA_FACTORY_ADDRESS,
    NOXA_FACTORY_CHAIN_ID,
    NOXA_FACTORY_CREATION_TX,
    NOXA_FACTORY_DEPLOYER_ADDRESS,
    NOXA_FACTORY_RUNTIME_CODE_HASH,
    NOXA_TOKEN_LAUNCHED_TOPIC,
    NoxaApiWatcher,
    NoxaLaunchEvent,
    NoxaLaunchWatcher,
    decode_noxa_launch_input,
)
from .sniper_profiles import (
    SniperProfile,
    noxa_profile_from_settings,
    sniper_profile_from_settings,
)
from .wallets import WalletPool, WalletPoolError


CONTRACT_ADDRESS_RE = re.compile(r"(?<![0-9A-Fa-f])0x[0-9A-Fa-f]{40}(?![0-9A-Fa-f])")
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
MAX_UINT128 = (1 << 128) - 1
MAX_UINT160 = (1 << 160) - 1
MAX_UINT48 = (1 << 48) - 1


class SniperError(RuntimeError):
    pass


class SniperNotReady(SniperError):
    pass


class SniperRouteNotFound(SniperError):
    pass


def _selector(signature: str) -> bytes:
    return keccak(text=signature)[:4]


def _event_topic(signature: str) -> str:
    return "0x" + keccak(text=signature).hex()


def _hex_bytes(value: str) -> bytes:
    raw = value[2:] if value.startswith("0x") else value
    if len(raw) % 2:
        raw = "0" + raw
    return bytes.fromhex(raw)


def _hex_data(value: bytes) -> str:
    return "0x" + value.hex()


def _address_word(value: str) -> str:
    raw = value[2:] if value.startswith("0x") else value
    if len(raw) < 40:
        raise ValueError("address topic is too short")
    return to_checksum_address("0x" + raw[-40:])


def _address_topic(value: str) -> str:
    """Encode an address for an indexed EVM log topic."""
    address = to_checksum_address(value)
    return "0x" + ("0" * 24) + address[2:].lower()


def _decode_return_address(value: Any) -> str:
    raw = str(value or "0x")
    body = raw[2:] if raw.startswith("0x") else raw
    if len(body) < 64:
        return ZERO_ADDRESS
    return to_checksum_address("0x" + body[-40:])


def _decode_uint(value: Any) -> int:
    raw = str(value or "0x")
    if raw in {"", "0x"}:
        return 0
    return int(raw, 16)


def normalize_token_address(value: str) -> str:
    text = str(value or "").strip()
    if not CONTRACT_ADDRESS_RE.fullmatch(text):
        raise ValueError("CA 必须是 0x 开头的 40 字节 EVM 合约地址")
    result = to_checksum_address(text)
    if result.lower() == ZERO_ADDRESS:
        raise ValueError("CA 不能是零地址")
    return result


def extract_contract_addresses(values: Iterable[str]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        for match in CONTRACT_ADDRESS_RE.findall(str(value or "")):
            address = to_checksum_address(match)
            key = address.lower()
            if key == ZERO_ADDRESS or key in seen:
                continue
            seen.add(key)
            result.append(address)
    return tuple(result)


def encode_erc20_balance_of(owner: str) -> str:
    return _hex_data(_selector("balanceOf(address)") + encode(["address"], [owner]))


def encode_erc20_allowance(owner: str, spender: str) -> str:
    return _hex_data(
        _selector("allowance(address,address)")
        + encode(["address", "address"], [owner, spender])
    )


def encode_erc20_approve(spender: str, amount: int) -> str:
    return _hex_data(
        _selector("approve(address,uint256)")
        + encode(["address", "uint256"], [spender, int(amount)])
    )


def encode_permit2_allowance(owner: str, token: str, spender: str) -> str:
    return _hex_data(
        _selector("allowance(address,address,address)")
        + encode(["address", "address", "address"], [owner, token, spender])
    )


def encode_permit2_approve(
    token: str,
    spender: str,
    amount: int,
    expiration: int,
) -> str:
    if not 0 <= int(amount) <= MAX_UINT160:
        raise ValueError("Permit2 amount exceeds uint160")
    if not 0 <= int(expiration) <= MAX_UINT48:
        raise ValueError("Permit2 expiration exceeds uint48")
    return _hex_data(
        _selector("approve(address,address,uint160,uint48)")
        + encode(
            ["address", "address", "uint160", "uint48"],
            [token, spender, int(amount), int(expiration)],
        )
    )


def encode_v2_get_pair(token_a: str, token_b: str) -> str:
    return _hex_data(
        _selector("getPair(address,address)")
        + encode(["address", "address"], [token_a, token_b])
    )


def encode_v3_get_pool(token_a: str, token_b: str, fee: int) -> str:
    return _hex_data(
        _selector("getPool(address,address,uint24)")
        + encode(["address", "address", "uint24"], [token_a, token_b, int(fee)])
    )


def encode_v4_get_liquidity(pool_id: str) -> str:
    raw = _hex_bytes(str(pool_id))
    if len(raw) != 32:
        raise ValueError("Uniswap v4 PoolId must be bytes32")
    return _hex_data(_selector("getLiquidity(bytes32)") + encode(["bytes32"], [raw]))


def encode_universal_router_v2(
    *,
    recipient: str,
    weth: str,
    token: str,
    amount_in: int,
    min_amount_out: int,
    deadline: int,
) -> str:
    # Universal Router command 0x08: V2_SWAP_EXACT_IN.
    command_input = encode(
        ["address", "uint256", "uint256", "address[]", "bool"],
        [recipient, int(amount_in), int(min_amount_out), [weth, token], True],
    )
    return _encode_universal_router_execute(b"\x08", [command_input], deadline)


def encode_universal_router_v3(
    *,
    recipient: str,
    weth: str,
    token: str,
    fee: int,
    amount_in: int,
    min_amount_out: int,
    deadline: int,
) -> str:
    # Universal Router command 0x00: V3_SWAP_EXACT_IN. The path fee is uint24 BE.
    path = bytes.fromhex(weth[2:]) + int(fee).to_bytes(3, "big") + bytes.fromhex(token[2:])
    # Robinhood's Universal Router extends V3_SWAP_EXACT_IN with one
    # per-hop price-floor vector.  An empty vector preserves ordinary v3
    # exact-input semantics while matching the deployed six-field ABI.
    command_input = encode(
        ["address", "uint256", "uint256", "bytes", "bool", "uint256[]"],
        [recipient, int(amount_in), int(min_amount_out), path, True, []],
    )
    return _encode_universal_router_execute(b"\x00", [command_input], deadline)


def encode_universal_router_v4(
    *,
    recipient: str,
    weth: str,
    token: str,
    fee: int,
    tick_spacing: int,
    hooks: str,
    amount_in: int,
    min_amount_out: int,
    deadline: int,
) -> str:
    # Universal Router command 0x10 (V4_SWAP), then IV4Router actions:
    # SWAP_EXACT_IN_SINGLE, SETTLE_ALL, TAKE_ALL.
    currency0, currency1 = sorted(
        (to_checksum_address(weth), to_checksum_address(token)),
        key=lambda item: int(item, 16),
    )
    zero_for_one = to_checksum_address(weth).lower() == currency0.lower()
    pool_key_type = "(address,address,uint24,int24,address)"
    exact_input = encode(
        [pool_key_type, "bool", "uint128", "uint128", "bytes"],
        [
            (currency0, currency1, int(fee), int(tick_spacing), hooks),
            zero_for_one,
            int(amount_in),
            int(min_amount_out),
            b"",
        ],
    )
    settle_all = encode(["address", "uint256"], [weth, int(amount_in)])
    take_all = encode(["address", "uint256"], [token, int(min_amount_out)])
    v4_input = encode(
        ["bytes", "bytes[]"],
        [b"\x06\x0c\x0f", [exact_input, settle_all, take_all]],
    )
    del recipient  # TAKE_ALL sends to the Universal Router caller.
    return _encode_universal_router_execute(b"\x10", [v4_input], deadline)


def _encode_universal_router_execute(
    commands: bytes,
    inputs: list[bytes],
    deadline: int,
) -> str:
    return _hex_data(
        _selector("execute(bytes,bytes[],uint256)")
        + encode(["bytes", "bytes[]", "uint256"], [commands, inputs, int(deadline)])
    )


@dataclass(frozen=True)
class PoolRoute:
    kind: str
    token: str
    pool_address: str
    fee: int = 0
    tick_spacing: int = 0
    hooks: str = ZERO_ADDRESS
    pool_id: str = ""
    block_number: int = 0
    source: str = "rpc"
    discovered_at: int = 0
    active_liquidity: int = 0
    liquidity_checked_at: int = 0

    def public_dict(self) -> dict[str, Any]:
        return asdict(self)


PAIR_CREATED_TOPIC = _event_topic(
    "PairCreated(address,address,address,uint256)"
)
POOL_CREATED_TOPIC = _event_topic(
    "PoolCreated(address,address,uint24,int24,address)"
)
INITIALIZE_TOPIC = _event_topic(
    "Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)"
)
MODIFY_LIQUIDITY_TOPIC = _event_topic(
    "ModifyLiquidity(bytes32,address,int24,int24,int256,bytes32)"
)


def parse_pool_log(
    value: dict[str, Any],
    *,
    weth: str,
    v2_factory: str,
    v3_factory: str,
    v4_pool_manager: str,
) -> PoolRoute | None:
    address = str(value.get("address", "")).lower()
    topics = [str(item) for item in value.get("topics", [])]
    if not topics:
        return None
    topic0 = topics[0].lower()
    block_raw = str(value.get("blockNumber") or "0x0")
    block_number = int(block_raw, 16) if block_raw.startswith("0x") else int(block_raw or 0)
    data = _hex_bytes(str(value.get("data") or "0x"))
    weth_lower = weth.lower()

    try:
        if address == v2_factory.lower() and topic0 == PAIR_CREATED_TOPIC.lower():
            if len(topics) < 3 or len(data) < 32:
                return None
            token0, token1 = _address_word(topics[1]), _address_word(topics[2])
            if weth_lower not in {token0.lower(), token1.lower()}:
                return None
            token = token1 if token0.lower() == weth_lower else token0
            pair = to_checksum_address("0x" + data[:32].hex()[-40:])
            return PoolRoute(
                kind="v2",
                token=token,
                pool_address=pair,
                block_number=block_number,
                source="logs",
                discovered_at=int(time.time()),
            )
        if address == v3_factory.lower() and topic0 == POOL_CREATED_TOPIC.lower():
            if len(topics) < 4 or len(data) < 64:
                return None
            token0, token1 = _address_word(topics[1]), _address_word(topics[2])
            if weth_lower not in {token0.lower(), token1.lower()}:
                return None
            token = token1 if token0.lower() == weth_lower else token0
            fee = int(topics[3], 16)
            tick_spacing, pool = decode(["int24", "address"], data[:64])
            return PoolRoute(
                kind="v3",
                token=token,
                pool_address=to_checksum_address(pool),
                fee=int(fee),
                tick_spacing=int(tick_spacing),
                block_number=block_number,
                source="logs",
                discovered_at=int(time.time()),
            )
        if address == v4_pool_manager.lower() and topic0 == INITIALIZE_TOPIC.lower():
            if len(topics) < 4:
                return None
            currency0, currency1 = _address_word(topics[2]), _address_word(topics[3])
            if weth_lower not in {currency0.lower(), currency1.lower()}:
                return None
            token = currency1 if currency0.lower() == weth_lower else currency0
            fee, tick_spacing, hooks, _sqrt_price, _tick = decode(
                ["uint24", "int24", "address", "uint160", "int24"], data
            )
            return PoolRoute(
                kind="v4",
                token=token,
                pool_address=to_checksum_address(v4_pool_manager),
                fee=int(fee),
                tick_spacing=int(tick_spacing),
                hooks=to_checksum_address(hooks),
                pool_id=topics[1],
                block_number=block_number,
                source="logs",
                discovered_at=int(time.time()),
            )
    except (ValueError, TypeError, OverflowError, DecodingError):
        return None
    return None


class PoolIndex:
    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._routes: dict[str, list[PoolRoute]] = {}
        self._versions: dict[str, int] = {}
        self._pool_tokens: dict[str, str] = {}

    def add(self, route: PoolRoute, *, notify: bool = True) -> None:
        key = route.token.lower()
        with self._condition:
            routes = self._routes.setdefault(key, [])
            identity = (
                route.kind,
                route.pool_address.lower(),
                route.fee,
                route.tick_spacing,
                route.hooks.lower(),
            )
            routes[:] = [
                item
                for item in routes
                if (
                    item.kind,
                    item.pool_address.lower(),
                    item.fee,
                    item.tick_spacing,
                    item.hooks.lower(),
                )
                != identity
            ]
            routes.append(route)
            routes[:] = routes[-20:]
            if route.pool_id:
                self._pool_tokens[route.pool_id.lower()] = key
            if notify:
                self._versions[key] = self._versions.get(key, 0) + 1
                self._condition.notify_all()

    def routes(self, token: str, *, kind: str | None = None) -> list[PoolRoute]:
        with self._condition:
            routes = list(self._routes.get(token.lower(), ()))
        if kind is not None:
            routes = [item for item in routes if item.kind == kind]
        return routes

    def choose(self, token: str, *, kind: str | None = None) -> PoolRoute | None:
        routes = self.routes(token, kind=kind)
        if not routes:
            return None
        priority = {"v4": 3, "v3": 2, "v2": 1}
        return max(
            routes,
            key=lambda item: (
                item.block_number,
                priority.get(item.kind, 0),
                item.discovered_at,
            ),
        )

    def wait(
        self,
        token: str,
        timeout: float,
        *,
        kind: str | None = None,
    ) -> PoolRoute | None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._condition:
            while True:
                routes = self._routes.get(token.lower(), ())
                if kind is None and routes:
                    break
                if kind is not None and any(item.kind == kind for item in routes):
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)
        return self.choose(token, kind=kind)

    def version(self, token: str) -> int:
        with self._condition:
            return self._versions.get(token.lower(), 0)

    def mark_modified(self, pool_id: str, block_number: int) -> bool:
        with self._condition:
            token_key = self._pool_tokens.get(str(pool_id).lower())
            if not token_key:
                return False
            routes = self._routes.get(token_key, [])
            routes[:] = [
                replace(
                    item,
                    block_number=max(item.block_number, int(block_number)),
                    active_liquidity=0,
                    liquidity_checked_at=0,
                )
                if item.pool_id.lower() == str(pool_id).lower()
                else item
                for item in routes
            ]
            self._versions[token_key] = self._versions.get(token_key, 0) + 1
            self._condition.notify_all()
            return True

    def wait_for_change(self, token: str, version: int, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        key = token.lower()
        with self._condition:
            while self._versions.get(key, 0) <= int(version):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True

    def state(self) -> dict[str, Any]:
        with self._condition:
            route_count = sum(len(value) for value in self._routes.values())
            token_count = len(self._routes)
            liquid_count = sum(
                1
                for routes in self._routes.values()
                for route in routes
                if route.active_liquidity > 0
            )
        return {
            "tokens": token_count,
            "routes": route_count,
            "liquid_routes": liquid_count,
        }


class PoolLogWatcher:
    """One narrowly filtered dRPC subscription; it deliberately avoids newHeads."""

    def __init__(
        self,
        *,
        wss_url: str,
        timeout: int,
        index: PoolIndex,
        weth: str,
        v2_factory: str,
        v3_factory: str,
        v4_pool_manager: str,
        protocols: tuple[str, ...] = ("v4",),
    ) -> None:
        self.wss_url = wss_url
        self.timeout = timeout
        self.index = index
        self.weth = weth
        self.v2_factory = v2_factory
        self.v3_factory = v3_factory
        self.v4_pool_manager = v4_pool_manager
        self.protocols = tuple(dict.fromkeys(str(item).lower() for item in protocols))
        self.connected = False
        self.last_event_at = 0
        self.last_block = 0
        self.last_error = ""
        self.reconnects = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._socket: websocket.WebSocket | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        if not self.wss_url:
            self.last_error = "ROBINHOOD_WSS_URL 未配置，无法实时监听池创建事件"
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="sniper-pool-logs",
            daemon=True,
        )
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            connection = self._socket
            self._socket = None
        if connection is not None:
            try:
                connection.close()
            except websocket.WebSocketException:
                pass
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=max(5, self.timeout + 2))
        if self._thread is None or not self._thread.is_alive():
            self._thread = None
        self.connected = False

    def _run_once(self) -> None:
        connection = websocket.create_connection(
            self.wss_url,
            timeout=max(1, self.timeout),
            enable_multithread=True,
        )
        connection.settimeout(1.0)
        with self._lock:
            self._socket = connection
        request_id = int(time.time() * 1_000) & 0x7FFFFFFF
        if self.protocols == ("v3",):
            log_filter = {
                "address": self.v3_factory,
                "topics": [POOL_CREATED_TOPIC],
            }
        elif self.protocols == ("v4",):
            log_filter = {
                "address": self.v4_pool_manager,
                "topics": [[INITIALIZE_TOPIC, MODIFY_LIQUIDITY_TOPIC]],
            }
        else:
            raise SniperError(
                "实时池日志器仅接受单一 live-ready 协议配置档"
            )
        request = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "eth_subscribe",
            "params": [
                "logs",
                log_filter,
            ],
        }
        connection.send(json.dumps(request, separators=(",", ":")))
        subscription = ""
        while not self._stop.is_set():
            try:
                payload = json.loads(connection.recv())
            except websocket.WebSocketTimeoutException:
                continue
            if payload.get("id") == request_id:
                if payload.get("error"):
                    error = payload["error"]
                    detail = error.get("message", str(error)) if isinstance(error, dict) else str(error)
                    raise SniperError(f"池日志订阅失败: {detail}")
                subscription = str(payload.get("result", ""))
                self.connected = bool(subscription)
                continue
            params = payload.get("params")
            if not isinstance(params, dict) or (
                subscription and str(params.get("subscription", "")) != subscription
            ):
                continue
            result = params.get("result")
            if not isinstance(result, dict) or result.get("removed"):
                continue
            topics = [str(item) for item in result.get("topics", [])]
            block_raw = str(result.get("blockNumber") or "0x0")
            block_number = (
                int(block_raw, 16)
                if block_raw.startswith("0x")
                else int(block_raw or 0)
            )
            if (
                len(topics) >= 2
                and topics[0].lower() == MODIFY_LIQUIDITY_TOPIC.lower()
            ):
                self.index.mark_modified(topics[1], block_number)
                self.last_event_at = int(time.time())
                self.last_block = max(self.last_block, block_number)
                continue
            route = parse_pool_log(
                result,
                weth=self.weth,
                v2_factory=self.v2_factory,
                v3_factory=self.v3_factory,
                v4_pool_manager=self.v4_pool_manager,
            )
            if route is not None:
                self.index.add(route)
                self.last_event_at = int(time.time())
                self.last_block = max(self.last_block, route.block_number)

    def _run(self) -> None:
        delay = 0.5
        while not self._stop.is_set():
            try:
                self._run_once()
            except (OSError, ValueError, SniperError, websocket.WebSocketException) as exc:
                if not self._stop.is_set():
                    self.last_error = str(exc)
                    self.reconnects += 1
            finally:
                self.connected = False
                with self._lock:
                    connection = self._socket
                    self._socket = None
                if connection is not None:
                    try:
                        connection.close()
                    except websocket.WebSocketException:
                        pass
            if self._stop.wait(delay):
                break
            delay = min(10.0, delay * 2)

    def state(self) -> dict[str, Any]:
        return {
            "configured": bool(self.wss_url),
            "connected": self.connected,
            "thread_alive": bool(self._thread and self._thread.is_alive()),
            "last_event_at": self.last_event_at,
            "last_block": self.last_block,
            "last_error": self.last_error,
            "reconnects": self.reconnects,
            "filter": (
                "Uniswap v3 Factory PoolCreated only; no newHeads"
                if self.protocols == ("v3",)
                else "Uniswap v4 PoolManager Initialize + ModifyLiquidity only; "
                "no newHeads"
            ),
        }


class PacedRpc:
    def __init__(self, url: str, *, timeout: int, min_interval: float) -> None:
        self.client = HttpRpcClient(url, timeout=timeout, retries=1)
        self.min_interval = max(0.0, float(min_interval))
        self._lock = threading.Lock()
        self._next_at = 0.0

    def _wait(self) -> None:
        delay = self._next_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)

    def call(self, method: str, params: list[Any] | None = None) -> Any:
        with self._lock:
            self._wait()
            try:
                return self.client.call(method, params)
            finally:
                self._next_at = time.monotonic() + self.min_interval

    def batch_call(self, calls: list[tuple[str, list[Any]]]) -> list[Any]:
        with self._lock:
            self._wait()
            try:
                return self.client.batch_call(calls)
            finally:
                # Many providers charge each JSON-RPC method inside a batch.
                self._next_at = time.monotonic() + self.min_interval * max(
                    1,
                    len(calls),
                )

    def send_raw_transaction(self, raw: bytes | str) -> str:
        with self._lock:
            self._wait()
            try:
                return self.client.send_raw_transaction(raw)
            finally:
                self._next_at = time.monotonic() + self.min_interval

    def close(self) -> None:
        self.client.close()


class SequencerBroadcaster:
    """Persistent write-only JSON-RPC connection to the official sequencer."""

    def __init__(self, url: str, *, timeout: int) -> None:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("sequencer URL must use http:// or https://")
        self.url = url
        self.parsed = parsed
        self.timeout = timeout
        self._connection: http.client.HTTPConnection | None = None
        self._lock = threading.Lock()
        self._request_id = 0

    def _new_connection(self) -> http.client.HTTPConnection:
        port = self.parsed.port
        if self.parsed.scheme == "https":
            return http.client.HTTPSConnection(
                self.parsed.hostname,
                port=port,
                timeout=self.timeout,
                context=ssl.create_default_context(),
            )
        return http.client.HTTPConnection(
            self.parsed.hostname,
            port=port,
            timeout=self.timeout,
        )

    def preconnect(self) -> None:
        with self._lock:
            if self._connection is None:
                self._connection = self._new_connection()
            self._connection.connect()

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def send_raw_transaction(self, raw: bytes | str, expected_hash: str) -> str:
        value = raw if isinstance(raw, str) else raw.hex()
        if not value.startswith("0x"):
            value = "0x" + value
        path = self.parsed.path or "/"
        if self.parsed.query:
            path += "?" + self.parsed.query
        last_error: Exception | None = None
        with self._lock:
            for attempt in range(2):
                try:
                    if self._connection is None:
                        self._connection = self._new_connection()
                    self._request_id += 1
                    payload = json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": self._request_id,
                            "method": "eth_sendRawTransaction",
                            "params": [value],
                        },
                        separators=(",", ":"),
                    ).encode("utf-8")
                    self._connection.request(
                        "POST",
                        path,
                        body=payload,
                        headers={
                            "Content-Type": "application/json",
                            "Accept": "application/json",
                            "Connection": "keep-alive",
                        },
                    )
                    response = self._connection.getresponse()
                    body = response.read()
                    if response.status < 200 or response.status >= 300:
                        raise SniperError(f"sequencer HTTP {response.status}")
                    result = json.loads(body)
                    if result.get("error"):
                        error = result["error"]
                        detail = error.get("message", str(error)) if isinstance(error, dict) else str(error)
                        if "already known" in detail.lower() or "known transaction" in detail.lower():
                            return expected_hash
                        raise SniperError(f"sequencer rejected transaction: {detail}")
                    returned = str(result.get("result", ""))
                    if returned.lower() != expected_hash.lower():
                        raise SniperError("sequencer returned a different transaction hash")
                    return returned
                except (
                    OSError,
                    TimeoutError,
                    socket.timeout,
                    ValueError,
                    http.client.HTTPException,
                    SniperError,
                ) as exc:
                    last_error = exc
                    if self._connection is not None:
                        self._connection.close()
                    self._connection = None
                    if attempt == 0:
                        continue
            raise SniperError(f"sequencer submit failed: {last_error}") from last_error


class SniperEngine:
    LIVE_CONFIRMATION = "LIVE_SNIPER_USDG_BUY_IS_IRREVERSIBLE"
    GENERIC_LIVE_CONFIRMATION = "LIVE_SNIPER_BUY_IS_IRREVERSIBLE"

    def __init__(
        self,
        settings: Any,
        store: Any,
        wallet_pool: WalletPool,
        wallet_lock: Callable[[str], threading.Lock],
    ) -> None:
        self.settings = settings
        self.store = store
        self.wallet_pool = wallet_pool
        self._wallet_lock_provider = wallet_lock
        self._state_lock = threading.RLock()
        self._preheat_lock = threading.Lock()
        self._noxa_factory_verification_lock = threading.Lock()
        self._receipt_settlement_lock = threading.Lock()
        self._ready_event = threading.Event()
        self._armed = False
        self._preheated = False
        self._preheating = False
        self._account: Any | None = None
        self._wallet_address = ""
        self._nonce: int | None = None
        self._gas_price = 0
        self._native_balance_wei = 0
        self._quote_balance_raw = 0
        self._session_spent_raw = 0
        self._session_generation = 0
        self._last_cache_refresh = 0
        self._error = ""
        self._warning = ""
        self._last_attempt: dict[str, Any] = {}
        self._latency_stages: list[dict[str, Any]] = []
        self._account_signals: dict[str, dict[str, Any]] = {}
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=100)
        self._shutdown = threading.Event()
        self._worker: threading.Thread | None = None
        self._seen_signals: set[str] = set()
        self._session_tokens: set[str] = set()
        self._settled_receipt_orders: set[int] = set()
        self._rpc: PacedRpc | None = None
        self._sequencer: SequencerBroadcaster | None = None
        self.pool_index = PoolIndex()
        self._noxa_event_queue: queue.Queue[NoxaLaunchEvent] = queue.Queue(maxsize=100)
        self._noxa_worker: threading.Thread | None = None
        self._noxa_candidates: list[dict[str, Any]] = []
        self._noxa_locked_token = ""
        self._noxa_x_confirmations: dict[str, dict[str, Any]] = {}
        self.weth_token = to_checksum_address(
            str(getattr(settings, "sniper_weth_address"))
        )
        self.router = to_checksum_address(
            str(getattr(settings, "sniper_universal_router_address"))
        )
        self.permit2 = to_checksum_address(str(getattr(settings, "sniper_permit2_address")))
        self.v2_factory = to_checksum_address(
            str(getattr(settings, "sniper_uniswap_v2_factory_address"))
        )
        self.v3_factory = to_checksum_address(
            str(getattr(settings, "sniper_uniswap_v3_factory_address"))
        )
        self.v4_pool_manager = to_checksum_address(
            str(getattr(settings, "sniper_uniswap_v4_pool_manager_address"))
        )
        self.v4_state_view = to_checksum_address(
            str(getattr(settings, "sniper_uniswap_v4_state_view_address"))
        )
        try:
            self.noxa_factory = to_checksum_address(
                str(
                    getattr(
                        settings,
                        "sniper_noxa_factory_address",
                        NOXA_FACTORY_ADDRESS,
                    )
                )
            )
            self.noxa_factory_deployer = to_checksum_address(
                str(
                    getattr(
                        settings,
                        "sniper_noxa_factory_deployer_address",
                        NOXA_FACTORY_DEPLOYER_ADDRESS,
                    )
                )
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("NOXA factory/deployer configuration is invalid") from exc

        generic_profile = sniper_profile_from_settings(settings)
        noxa_profile = noxa_profile_from_settings(settings)
        self._profile_catalog: dict[str, SniperProfile] = {
            generic_profile.profile_id: generic_profile,
            noxa_profile.profile_id: noxa_profile,
        }
        runtime_state = store.runtime()
        selected_profile = str(
            runtime_state.get("sniper_active_profile_v1", "") or ""
        )
        self.profile = self._profile_catalog.get(selected_profile, generic_profile)
        self.quote_token = self.profile.quote_token
        self.quote_symbol = self.profile.quote_symbol
        self.quote_decimals = self.profile.quote_decimals
        self.signal_sources = frozenset(self.profile.signal_sources)

        factory_confirmation = runtime_state.get(
            "sniper_noxa_factory_confirmation_v1", {}
        )
        factory_confirmation = (
            factory_confirmation if isinstance(factory_confirmation, dict) else {}
        )
        self._noxa_factory_epoch = max(
            1,
            int(factory_confirmation.get("epoch", 1) or 1),
        )
        # A persisted verification is audit evidence only.  Every real ARM
        # transition must re-read the chain before this session may trust it.
        self._noxa_factory_confirmed = False
        self._noxa_factory_fingerprint = ""
        self._noxa_factory_verified_block = 0
        expected_fingerprint = self._noxa_expected_factory_fingerprint()
        persisted_fingerprint = str(
            factory_confirmation.get("fingerprint", "") or ""
        )
        self._noxa_factory_evidence = (
            dict(factory_confirmation)
            if factory_confirmation.get("mode") == "auto_verified"
            and persisted_fingerprint.lower() == expected_fingerprint.lower()
            else {}
        )
        launch_runtime = runtime_state.get("sniper_noxa_launch_watch_v1", {})
        launch_runtime = launch_runtime if isinstance(launch_runtime, dict) else {}
        candidates = launch_runtime.get("candidates", [])
        if isinstance(candidates, list):
            self._noxa_candidates = [
                dict(item) for item in candidates[-20:] if isinstance(item, dict)
            ]
            for item in self._noxa_candidates:
                item["execution_eligible"] = False
                if str(item.get("classification", "")) != "test":
                    item["blocked_reason"] = "历史候选只保留作观察记录"
        self._noxa_locked_token = str(
            launch_runtime.get("locked_token", "") or ""
        )

        self.pool_watcher: PoolLogWatcher
        self.noxa_watcher: NoxaLaunchWatcher
        self.noxa_api_watcher: NoxaApiWatcher
        self._rebuild_watchers()
        runtime = self._runtime_for_profile(runtime_state, self.profile)
        runtime = runtime if isinstance(runtime, dict) else {}
        runtime_quote = str(runtime.get("quote_token", "") or "").lower()
        runtime_profile = str(runtime.get("profile_id", "") or "")
        explicit_quote = bool(
            str(getattr(settings, "sniper_quote_token_address", "") or "").strip()
        )
        if (
            (runtime_quote and runtime_quote != self.quote_token.lower())
            or (runtime_profile and runtime_profile != self.profile.profile_id)
            or (explicit_quote and not runtime_quote)
        ):
            # Raw units are asset-specific. Never carry a cached amount across a
            # quote-token/profile change, even when both assets use ERC-20.
            runtime = {}
            self._warning = "报价资产或配置档已变化；未沿用上一配置档的 raw 买入额度"
        default_amount = (
            int(getattr(settings, "sniper_amount_in_raw", 0) or 0)
            if self.profile.platform == "generic"
            else 0
        )
        default_minimum = (
            int(getattr(settings, "sniper_min_amount_out_raw", 1) or 1)
            if self.profile.platform == "generic"
            else 1
        )
        default_limit = (
            int(getattr(settings, "sniper_session_spend_limit_raw", 0) or 0)
            if self.profile.platform == "generic"
            else 0
        )
        self._amount_in_raw = int(runtime.get("amount_in_raw", default_amount) or 0)
        self._min_amount_out_raw = max(
            1,
            int(
                runtime.get(
                    "min_amount_out_raw",
                    default_minimum,
                )
                or 1
            ),
        )
        self._session_spend_limit_raw = int(
            runtime.get(
                "session_spend_limit_raw",
                default_limit,
            )
            or 0
        )

    def _runtime_for_profile(
        self,
        runtime_state: dict[str, Any],
        profile: SniperProfile,
    ) -> dict[str, Any]:
        by_profile = runtime_state.get("sniper_settings_by_profile_v1", {})
        if isinstance(by_profile, dict):
            value = by_profile.get(profile.profile_id)
            if isinstance(value, dict):
                return dict(value)
        if profile.platform != "generic":
            return {}
        value = runtime_state.get("sniper_settings_v2", {})
        return dict(value) if isinstance(value, dict) else {}

    def _rebuild_watchers(self) -> None:
        self.pool_watcher = PoolLogWatcher(
            wss_url=self._read_wss_url(self.settings),
            timeout=int(getattr(self.settings, "request_timeout_seconds", 12)),
            index=self.pool_index,
            weth=self.quote_token,
            v2_factory=self.v2_factory,
            v3_factory=self.v3_factory,
            v4_pool_manager=self.v4_pool_manager,
            protocols=self.profile.route_protocols,
        )
        self.noxa_watcher = NoxaLaunchWatcher(
            wss_url=self._read_wss_url(self.settings),
            timeout=int(getattr(self.settings, "request_timeout_seconds", 12)),
            factory_address=self.noxa_factory,
            on_event=self._on_noxa_launch_event,
        )
        if self._noxa_factory_confirmed:
            self.noxa_watcher.confirm_factory(self.noxa_factory)
        self.noxa_api_watcher = NoxaApiWatcher(
            self._on_noxa_api_items,
            api_url=str(
                getattr(
                    self.settings,
                    "sniper_noxa_api_url",
                    "https://api.noxa.fi/api/tokens",
                )
            ),
            poll_seconds=float(
                getattr(self.settings, "sniper_noxa_api_poll_seconds", 2.0)
            ),
            timeout=int(getattr(self.settings, "request_timeout_seconds", 12)),
        )

    @property
    def armed(self) -> bool:
        with self._state_lock:
            return self._armed

    @property
    def wallet_slot(self) -> str:
        return self.profile.wallet_slot

    def _profile_catalog_public(self) -> list[dict[str, Any]]:
        return [
            {
                "id": profile.profile_id,
                "label": profile.label,
                "platform": profile.platform,
                "quote_symbol": profile.quote_symbol,
                "quote_decimals": profile.quote_decimals,
                "protocol": profile.route_protocols[0],
                "active": profile.profile_id == self.profile.profile_id,
            }
            for profile in self._profile_catalog.values()
        ]

    def _load_profile_amounts(self, profile: SniperProfile) -> None:
        runtime = self._runtime_for_profile(self.store.runtime(), profile)
        if runtime:
            quote = str(runtime.get("quote_token", "") or "").lower()
            if quote and quote != profile.quote_token.lower():
                runtime = {}
        if profile.platform == "generic":
            default_amount = int(
                getattr(self.settings, "sniper_amount_in_raw", 0) or 0
            )
            default_minimum = int(
                getattr(self.settings, "sniper_min_amount_out_raw", 1) or 1
            )
            default_limit = int(
                getattr(self.settings, "sniper_session_spend_limit_raw", 0) or 0
            )
        else:
            default_amount, default_minimum, default_limit = 0, 1, 0
        self._amount_in_raw = int(runtime.get("amount_in_raw", default_amount) or 0)
        self._min_amount_out_raw = max(
            1,
            int(runtime.get("min_amount_out_raw", default_minimum) or 1),
        )
        self._session_spend_limit_raw = int(
            runtime.get("session_spend_limit_raw", default_limit) or 0
        )

    def select_profile(self, profile_id: str) -> dict[str, Any]:
        requested = str(profile_id or "").strip()
        profile = self._profile_catalog.get(requested)
        if profile is None:
            raise ValueError(f"未知狙击配置档: {requested}")
        with self._state_lock:
            if self._armed or self._preheated or self._preheating:
                raise SniperError("切换配置档前必须 STOP；不会热切报价资产和授权")
            if profile.profile_id == self.profile.profile_id:
                return self.status()
        self.pool_watcher.close()
        self.noxa_watcher.close()
        self.noxa_api_watcher.close()
        with self._state_lock:
            self.profile = profile
            self.quote_token = profile.quote_token
            self.quote_symbol = profile.quote_symbol
            self.quote_decimals = profile.quote_decimals
            self.signal_sources = frozenset(profile.signal_sources)
            self.pool_index = PoolIndex()
            self._account = None
            self._wallet_address = ""
            self._nonce = None
            self._gas_price = 0
            self._native_balance_wei = 0
            self._quote_balance_raw = 0
            self._session_spent_raw = 0
            self._session_tokens.clear()
            self._ready_event.clear()
            self._last_attempt = {}
            self._latency_stages = []
            self._load_profile_amounts(profile)
            self._warning = (
                f"已切换到 {profile.label}；raw 金额、授权和路由缓存已隔离，"
                "请重新设置额度后 ARM / PREHEAT"
            )
            self._error = ""
            self._rebuild_watchers()
        self.store.set_runtime("sniper_active_profile_v1", profile.profile_id)
        return self.status()

    @staticmethod
    def _noxa_expected_factory_fingerprint() -> str:
        identity = "|".join(
            (
                "noxa-factory-auto-v1",
                str(NOXA_FACTORY_CHAIN_ID),
                NOXA_FACTORY_ADDRESS.lower(),
                NOXA_FACTORY_RUNTIME_CODE_HASH.lower(),
                NOXA_FACTORY_CREATION_TX.lower(),
                NOXA_FACTORY_DEPLOYER_ADDRESS.lower(),
            )
        )
        return "0x" + keccak(text=identity).hex()

    @staticmethod
    def _noxa_runtime_code_hash(code: Any) -> str:
        text = str(code or "").strip()
        if text in {"", "0x", "0x0"}:
            raise SniperNotReady("NOXA Factory 链上代码为空")
        try:
            raw = _hex_bytes(text)
        except ValueError as exc:
            raise SniperNotReady("NOXA Factory runtime code 不是有效 hex") from exc
        if not raw:
            raise SniperNotReady("NOXA Factory 链上代码为空")
        return "0x" + keccak(raw).hex()

    def _verify_noxa_factory_onchain(self) -> dict[str, Any]:
        if self.noxa_factory.lower() == NOXA_DISABLED_FACTORY_ADDRESS.lower():
            raise SniperNotReady("NOXA 旧 Factory 已永久禁用")
        if self.noxa_factory.lower() != NOXA_FACTORY_ADDRESS.lower():
            raise SniperNotReady("NOXA Factory 不匹配内置可信锚")
        if self.noxa_factory_deployer.lower() != NOXA_FACTORY_DEPLOYER_ADDRESS.lower():
            raise SniperNotReady("NOXA Factory deployer 不匹配内置可信锚")
        configured_chain = int(getattr(self.settings, "robinhood_chain_id", 0) or 0)
        if configured_chain != NOXA_FACTORY_CHAIN_ID:
            raise SniperNotReady(
                f"NOXA 配置链错误：期望 {NOXA_FACTORY_CHAIN_ID}，实际 {configured_chain}"
            )

        rpc = self._ensure_rpc()
        evidence_calls = [
            ("eth_chainId", []),
            ("eth_getCode", [self.noxa_factory, "latest"]),
            ("eth_getTransactionByHash", [NOXA_FACTORY_CREATION_TX]),
            ("eth_getTransactionReceipt", [NOXA_FACTORY_CREATION_TX]),
        ]
        try:
            chain_raw, factory_code, transaction, receipt = rpc.batch_call(
                evidence_calls
            )
        except (HttpRpcError, IndexError, TypeError, ValueError) as exc:
            raise SniperNotReady(f"NOXA Factory 链上验真失败: {exc}") from exc

        try:
            actual_chain = _decode_uint(chain_raw)
        except (TypeError, ValueError) as exc:
            raise SniperNotReady("NOXA Factory 验真返回了无效 chainId") from exc
        if actual_chain != NOXA_FACTORY_CHAIN_ID:
            raise SniperNotReady(
                f"NOXA Factory 链错误：期望 {NOXA_FACTORY_CHAIN_ID}，实际 {actual_chain}"
            )

        runtime_code_hash = self._noxa_runtime_code_hash(factory_code)
        if runtime_code_hash.lower() != NOXA_FACTORY_RUNTIME_CODE_HASH.lower():
            raise SniperNotReady(
                "NOXA Factory runtime code hash 不匹配可信锚"
            )
        if not isinstance(transaction, dict):
            raise SniperNotReady("NOXA Factory creation transaction 不存在")
        if not isinstance(receipt, dict):
            raise SniperNotReady("NOXA Factory creation receipt 不存在")

        tx_hash = str(transaction.get("hash", "") or "")
        receipt_hash = str(receipt.get("transactionHash", "") or "")
        if tx_hash.lower() != NOXA_FACTORY_CREATION_TX.lower():
            raise SniperNotReady("NOXA Factory creation transaction hash 不匹配")
        if receipt_hash.lower() != NOXA_FACTORY_CREATION_TX.lower():
            raise SniperNotReady("NOXA Factory creation receipt hash 不匹配")
        if transaction.get("to") not in {None, "", "0x", "0x0"}:
            raise SniperNotReady("NOXA Factory creation transaction 不是顶层合约创建")
        try:
            deployer = normalize_token_address(str(transaction.get("from", "") or ""))
            deployed_address = normalize_token_address(
                str(receipt.get("contractAddress", "") or "")
            )
            receipt_status = _decode_uint(receipt.get("status"))
            deployed_block = _decode_uint(receipt.get("blockNumber"))
            tx_block = _decode_uint(transaction.get("blockNumber"))
        except (TypeError, ValueError) as exc:
            raise SniperNotReady("NOXA Factory creation 证据格式无效") from exc
        if deployer.lower() != NOXA_FACTORY_DEPLOYER_ADDRESS.lower():
            raise SniperNotReady("NOXA Factory creation deployer 不匹配")
        if deployed_address.lower() != NOXA_FACTORY_ADDRESS.lower():
            raise SniperNotReady("NOXA Factory creation receipt 合约地址不匹配")
        if receipt_status != 1:
            raise SniperNotReady("NOXA Factory creation transaction 链上失败")
        if deployed_block <= 0 or tx_block != deployed_block:
            raise SniperNotReady("NOXA Factory creation block 证据不一致")

        # This barrier is intentionally a separate paced RPC after the evidence
        # batch.  Batch execution order/snapshot semantics are provider-specific.
        try:
            verified_block = _decode_uint(rpc.call("eth_blockNumber", []))
        except (HttpRpcError, TypeError, ValueError) as exc:
            raise SniperNotReady("NOXA Factory verified block 获取失败") from exc
        if verified_block < deployed_block:
            raise SniperNotReady("NOXA Factory verified block 早于部署区块")

        return {
            "mode": "auto_verified",
            "address": self.noxa_factory,
            "chain_id": NOXA_FACTORY_CHAIN_ID,
            "runtime_code_hash": runtime_code_hash,
            "creation_tx": NOXA_FACTORY_CREATION_TX,
            "deployer": NOXA_FACTORY_DEPLOYER_ADDRESS,
            "deployed_block": deployed_block,
            "verified_block": verified_block,
            "fingerprint": self._noxa_expected_factory_fingerprint(),
            "verified_at_ms": int(time.time() * 1_000),
        }

    def _commit_noxa_factory_verification(
        self,
        evidence: dict[str, Any],
    ) -> dict[str, Any]:
        with self._state_lock:
            self._noxa_factory_epoch += 1
            payload = {
                **dict(evidence),
                "confirmed": True,
                "epoch": self._noxa_factory_epoch,
            }
            self._noxa_factory_confirmed = True
            self._noxa_factory_fingerprint = str(payload["fingerprint"])
            self._noxa_factory_verified_block = int(payload["verified_block"])
            self._noxa_factory_evidence = dict(payload)
            self._noxa_locked_token = ""
            for item in self._noxa_candidates:
                item["execution_eligible"] = False
                item["blocked_reason"] = (
                    "Factory 自动验真 epoch 已变化；旧事件只观察不执行"
                )
        self.noxa_watcher.confirm_factory(self.noxa_factory)
        self.store.set_runtime("sniper_noxa_factory_confirmation_v1", payload)
        self._persist_noxa_launch_watch()
        return payload

    def _revoke_noxa_factory_verification(self, reason: str) -> None:
        with self._state_lock:
            self._noxa_factory_epoch += 1
            self._noxa_factory_confirmed = False
            self._noxa_factory_fingerprint = ""
            self._noxa_factory_verified_block = 0
            self._noxa_locked_token = ""
            self._noxa_factory_evidence = {
                "mode": "revoked",
                "address": self.noxa_factory,
                "confirmed": False,
                "epoch": self._noxa_factory_epoch,
                "reason": str(reason or "revoked"),
                "revoked_at_ms": int(time.time() * 1_000),
            }
            for item in self._noxa_candidates:
                item["execution_eligible"] = False
                item["blocked_reason"] = "Factory 自动验真已失效；旧事件只观察不执行"
            payload = dict(self._noxa_factory_evidence)
        self.noxa_watcher.set_factory_candidate(self.noxa_factory)
        self.store.set_runtime("sniper_noxa_factory_confirmation_v1", payload)
        self._persist_noxa_launch_watch()

    def confirm_noxa_factory(
        self,
        address: str,
        *,
        confirmed: bool = True,
    ) -> dict[str, Any]:
        candidate = normalize_token_address(address)
        if candidate.lower() == NOXA_DISABLED_FACTORY_ADDRESS.lower():
            raise ValueError("该 NOXA 旧 Factory 已链上停用，永久拒绝")
        if candidate.lower() != NOXA_FACTORY_ADDRESS.lower():
            raise ValueError("地址不是 NOXA 内置可信 Factory")
        with self._noxa_factory_verification_lock:
            with self._state_lock:
                if self._armed or self._preheated or self._preheating:
                    raise SniperError("验证或撤销 Factory 前必须 STOP")
            if confirmed:
                evidence = self._verify_noxa_factory_onchain()
                with self._state_lock:
                    if self._armed or self._preheated or self._preheating:
                        raise SniperError("Factory 验真期间狙击器状态已变化")
                self._commit_noxa_factory_verification(evidence)
            else:
                self._revoke_noxa_factory_verification("api_revoked")
        return self.status()

    @staticmethod
    def _read_wss_url(settings: Any) -> str:
        value = str(getattr(settings, "sniper_read_rpc_url", "") or "")
        if value.lower().startswith(("ws://", "wss://")):
            return value
        return str(getattr(settings, "robinhood_wss_url", "") or "")

    @staticmethod
    def _read_http_url(settings: Any) -> str:
        value = str(getattr(settings, "sniper_read_rpc_url", "") or "")
        if value.lower().startswith("wss://"):
            return "https://" + value.split("://", 1)[1]
        if value.lower().startswith("ws://"):
            return "http://" + value.split("://", 1)[1]
        if value.lower().startswith(("http://", "https://")):
            return value
        return str(getattr(settings, "robinhood_http_url", "") or "")

    def _live_confirmed(self) -> bool:
        value = getattr(self.settings, "sniper_live_confirmed", None)
        if value is not None:
            return bool(value)
        import os

        return os.getenv("SNIPER_LIVE_CONFIRMATION", "").strip() in {
            self.GENERIC_LIVE_CONFIRMATION,
            self.LIVE_CONFIRMATION,
        }

    def _ensure_rpc(self) -> PacedRpc:
        if self._rpc is not None:
            return self._rpc
        url = self._read_http_url(self.settings)
        if not url:
            raise SniperNotReady("ROBINHOOD_HTTP_URL/ROBINHOOD_WSS_URL 未配置")
        self._rpc = PacedRpc(
            url,
            timeout=int(getattr(self.settings, "request_timeout_seconds", 12)),
            min_interval=float(
                getattr(self.settings, "sniper_rpc_min_interval_seconds", 0.10)
            ),
        )
        return self._rpc

    def _ensure_sequencer(self) -> SequencerBroadcaster:
        if self._sequencer is None:
            self._sequencer = SequencerBroadcaster(
                str(
                    getattr(
                        self.settings,
                        "sniper_submit_url",
                        "https://sequencer.mainnet.chain.robinhood.com",
                    )
                ),
                timeout=int(getattr(self.settings, "request_timeout_seconds", 12)),
            )
        return self._sequencer

    def _ensure_worker(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._shutdown.clear()
        self._worker = threading.Thread(
            target=self._run_worker,
            name="sniper-executor",
            daemon=True,
        )
        self._worker.start()

    def start(self) -> dict[str, Any]:
        with self._state_lock:
            if self._armed:
                return self.status()
            request_generation = self._session_generation
        if not self._live_confirmed():
            raise SniperNotReady(
                "未配置 SNIPER_LIVE_CONFIRMATION；本模块没有 dry-run，拒绝以假模式启动"
            )
        if self._amount_in_raw <= 0:
            raise SniperNotReady(f"请先设置大于 0 的单笔 {self.quote_symbol} 买入量")
        if self._session_spend_limit_raw < self._amount_in_raw:
            raise SniperNotReady("session spend limit 必须不小于单笔买入量")
        if self._amount_in_raw > MAX_UINT128:
            raise SniperNotReady("单笔买入量超过 Uniswap v4 uint128")
        if self._min_amount_out_raw > MAX_UINT128:
            raise SniperNotReady("最小获得超过 Uniswap v4 uint128")
        if self._session_spend_limit_raw > MAX_UINT160:
            raise SniperNotReady("会话支出上限超过 Permit2 uint160")
        noxa_arm = "noxa" in self.signal_sources
        verification_lock_acquired = False
        if noxa_arm:
            self._noxa_factory_verification_lock.acquire()
            verification_lock_acquired = True
        try:
            # A second concurrent START waits for the first verification and then
            # observes the already-armed session instead of verifying twice.
            with self._state_lock:
                if self._armed:
                    return self.status()
                if self._session_generation != request_generation:
                    raise SniperNotReady("ARM 请求已被 STOP 或其他状态变更取消")
                start_generation = request_generation
            try:
                wallet = self.wallet_pool.wallet(self.wallet_slot)
                wallet_address = str(wallet.get("address", ""))
            except WalletPoolError as exc:
                raise SniperNotReady(str(exc)) from exc
            if wallet_address and self.store.has_nonterminal_launch_jobs(
                (wallet_address,)
            ):
                raise SniperNotReady(
                    f"{self.wallet_slot} 仍有发币交易占用；请等待该 nonce 队列完成后再 ARM"
                )
            self._ensure_rpc()
            self._reconcile_inflight_orders()
            evidence = self._verify_noxa_factory_onchain() if noxa_arm else None

            # State activation and watcher start share one lock.  STOP cannot
            # interleave after verification and leave background watchers alive.
            with self._state_lock:
                if self._armed:
                    return self.status()
                if self._session_generation != start_generation:
                    raise SniperNotReady("ARM 验真期间狙击器状态已变化")
                if evidence is not None:
                    self._commit_noxa_factory_verification(evidence)
                self._session_generation += 1
                self._armed = True
                self._preheated = False
                self._session_spent_raw = 0
                self._session_tokens.clear()
                if noxa_arm:
                    self._noxa_locked_token = ""
                    self._noxa_x_confirmations.clear()
                    for item in self._noxa_candidates:
                        item["execution_eligible"] = False
                        item["blocked_reason"] = "上一 ARM 会话候选只保留作观察记录"
                self._ready_event.clear()
                self._error = ""
                self._warning = "等待 PREHEAT；PREHEAT 可能发送真实授权交易"
                self._ensure_worker()
                self.pool_watcher.start()
                if noxa_arm:
                    self._ensure_noxa_worker()
                    self.noxa_watcher.start()
                    self.noxa_api_watcher.start()
                    self._persist_noxa_launch_watch()
        except Exception as exc:
            if noxa_arm:
                self._revoke_noxa_factory_verification(
                    f"auto_verification_failed: {exc}"
                )
            raise
        finally:
            if verification_lock_acquired:
                self._noxa_factory_verification_lock.release()
        return self.status()

    def _reconcile_inflight_orders(self) -> None:
        getter = getattr(self.store, "inflight_sniper_orders", None)
        if not callable(getter):
            return
        unresolved: list[str] = []
        for order in getter(self.wallet_slot, limit=100):
            order_id = int(order.get("order_id", order.get("id", 0)) or 0)
            tx_hash = str(order.get("tx_hash", "")).strip()
            if not order_id or not tx_hash:
                unresolved.append(f"order-{order_id or '?'}")
                continue
            try:
                receipt = self._ensure_rpc().call(
                    "eth_getTransactionReceipt",
                    [tx_hash],
                )
            except HttpRpcError as exc:
                raise SniperNotReady(f"检查历史狙击回执失败: {exc}") from exc
            if not isinstance(receipt, dict):
                unresolved.append(tx_hash)
                continue
            success = int(str(receipt.get("status", "0x0")), 16) == 1
            self.store.update_sniper_order(
                order_id,
                status="confirmed" if success else "reverted",
                now=int(time.time()),
                error="" if success else "历史狙击交易链上回滚",
                metadata={"receipt": receipt, "reconciled_on_arm": True},
            )
        if unresolved:
            preview = ", ".join(unresolved[:3])
            raise SniperNotReady(
                f"钱包 1 仍有未决狙击交易（{preview}）；确认回执前拒绝新的 ARM"
            )

    def stop(self) -> dict[str, Any]:
        with self._state_lock:
            self._session_generation += 1
            self._armed = False
            self._preheated = False
            self._ready_event.clear()
            wallet_address = self._wallet_address
            self._account = None
            self._nonce = None
            self._gas_price = 0
            self._warning = ""
        self._cancel_queued_orders()
        # STOP is a broadcast barrier: an approval or buy that already passed
        # its final state check finishes before STOP returns.
        if wallet_address:
            with self._wallet_lock_provider(wallet_address):
                pass
        self.pool_watcher.close()
        self.noxa_watcher.close()
        self.noxa_api_watcher.close()
        if self._sequencer is not None:
            self._sequencer.close()
        return self.status()

    def _cancel_queued_orders(self) -> None:
        while True:
            try:
                order = self._queue.get_nowait()
            except queue.Empty:
                return
            try:
                if order.get("shutdown"):
                    continue
                order_id = int(order.get("order_id", 0) or 0)
                if order_id:
                    self.store.update_sniper_order(
                        order_id,
                        status="cancelled",
                        now=int(time.time()),
                        error="STOP 已取消尚未执行的旧 ARM 会话订单",
                    )
            finally:
                self._queue.task_done()

    def close(self) -> None:
        self.stop()
        self._shutdown.set()
        try:
            self._queue.put_nowait({"shutdown": True})
        except queue.Full:
            pass
        if self._worker and self._worker is not threading.current_thread():
            self._worker.join(timeout=5)
        self._worker = None
        if self._noxa_worker and self._noxa_worker is not threading.current_thread():
            self._noxa_worker.join(timeout=2)
        self._noxa_worker = None
        if self._rpc is not None:
            self._rpc.close()
            self._rpc = None

    def update_settings(
        self,
        *,
        amount_in_raw: int,
        min_amount_out_raw: int,
        session_spend_limit_raw: int,
    ) -> dict[str, Any]:
        amount = int(amount_in_raw)
        minimum = int(min_amount_out_raw)
        limit = int(session_spend_limit_raw)
        if amount <= 0:
            raise ValueError("amount_in_raw 必须大于 0")
        if minimum < 1:
            raise ValueError("min_amount_out_raw 至少为 1；不允许完全无最小获得")
        if limit < amount:
            raise ValueError("session_spend_limit_raw 必须不小于 amount_in_raw")
        if amount > MAX_UINT128:
            raise ValueError("amount_in_raw exceeds Uniswap v4 uint128")
        if minimum > MAX_UINT128:
            raise ValueError("min_amount_out_raw exceeds Uniswap v4 uint128")
        if limit > MAX_UINT160:
            raise ValueError("session spend limit exceeds Permit2 uint160")
        with self._state_lock:
            if self._preheated or self._preheating:
                raise SniperError("已预热时不能改额度；请先 STOP 后重新设置和预热")
            self._amount_in_raw = amount
            self._min_amount_out_raw = minimum
            self._session_spend_limit_raw = limit
        profile_settings = {
            "amount_in_raw": amount,
            "min_amount_out_raw": minimum,
            "session_spend_limit_raw": limit,
            "quote_token": self.quote_token,
            "quote_symbol": self.quote_symbol,
            "quote_decimals": self.quote_decimals,
            "profile_id": self.profile.profile_id,
            "chain_id": self.profile.chain_id,
            "route_protocols": list(self.profile.route_protocols),
        }
        runtime_state = self.store.runtime()
        by_profile = runtime_state.get("sniper_settings_by_profile_v1", {})
        by_profile = dict(by_profile) if isinstance(by_profile, dict) else {}
        by_profile[self.profile.profile_id] = profile_settings
        self.store.set_runtime("sniper_settings_by_profile_v1", by_profile)
        # Keep the legacy key as a readable last-used snapshot.  Quote/profile
        # checks above prevent it from crossing asset boundaries.
        self.store.set_runtime("sniper_settings_v2", profile_settings)
        return self.status()

    def _unlock_wallet(self) -> Any:
        try:
            wallet = self.wallet_pool.wallet(self.wallet_slot)
            if not bool(wallet.get("enabled", True)):
                raise SniperNotReady(f"{self.wallet_slot} 已禁用")
            expected = str(wallet.get("address", ""))
            encrypted = json.loads(
                self.wallet_pool.keyfile_path(self.wallet_slot).read_text(encoding="utf-8")
            )
            private_key = Account.decrypt(
                encrypted,
                str(getattr(self.settings, "wallet_keystore_password", "")),
            )
            account = Account.from_key(private_key)
        except (WalletPoolError, ValueError, KeyError, json.JSONDecodeError) as exc:
            raise SniperNotReady(f"无法解锁 {self.wallet_slot}: {exc}") from exc
        if not expected or account.address.lower() != expected.lower():
            raise SniperNotReady(f"{self.wallet_slot} 注册地址与 keyfile 不一致")
        return account

    @staticmethod
    def _eth_call(to: str, data: str) -> tuple[str, list[Any]]:
        return "eth_call", [{"to": to, "data": data}, "latest"]

    def preheat(self) -> dict[str, Any]:
        with self._preheat_lock:
            with self._state_lock:
                if not self._armed:
                    raise SniperNotReady("请先 ARM 狙击器")
                if self._preheated:
                    return self.status()
                session_generation = self._session_generation
                self._preheating = True
            try:
                return self._preheat_impl(session_generation)
            finally:
                with self._state_lock:
                    self._preheating = False

    def _preheat_impl(self, session_generation: int) -> dict[str, Any]:
        rpc = self._ensure_rpc()
        account = self._unlock_wallet()
        chain_id = int(getattr(self.settings, "robinhood_chain_id", 4663))
        route_guard_address = (
            self.v3_factory
            if self.profile.route_protocols == ("v3",)
            else self.v4_state_view
        )
        route_guard_name = (
            "Uniswap v3 Factory"
            if self.profile.route_protocols == ("v3",)
            else "Uniswap v4 StateView"
        )
        noxa_preheat = self.profile.platform == "noxa"
        calls: list[tuple[str, list[Any]]] = [
            ("eth_chainId", []),
            ("eth_getCode", [self.quote_token, "latest"]),
            ("eth_getCode", [self.router, "latest"]),
            ("eth_getCode", [self.permit2, "latest"]),
            ("eth_getCode", [route_guard_address, "latest"]),
            ("eth_getTransactionCount", [account.address, "pending"]),
            ("eth_gasPrice", []),
            ("eth_getBalance", [account.address, "pending"]),
            self._eth_call(
                self.quote_token,
                encode_erc20_balance_of(account.address),
            ),
            self._eth_call(
                self.quote_token,
                encode_erc20_allowance(account.address, self.permit2),
            ),
            self._eth_call(
                self.permit2,
                encode_permit2_allowance(
                    account.address,
                    self.quote_token,
                    self.router,
                ),
            ),
        ]
        if noxa_preheat:
            calls.append(("eth_getCode", [self.noxa_factory, "latest"]))
        try:
            results = rpc.batch_call(calls)
            (
                chain_raw,
                quote_code,
                router_code,
                permit2_code,
                route_guard_code,
                nonce_raw,
                gas_raw,
                native_raw,
                quote_balance_raw,
                quote_allowance_raw,
                permit2_allowance_raw,
            ) = results[:11]
            noxa_factory_code = results[11] if noxa_preheat else ""
        except (HttpRpcError, IndexError, TypeError, ValueError) as exc:
            if noxa_preheat:
                self._revoke_noxa_factory_verification(
                    f"preheat_factory_recheck_failed: {exc}"
                )
            raise SniperNotReady(str(exc)) from exc
        try:
            actual_chain = int(str(chain_raw), 16)
        except (TypeError, ValueError) as exc:
            if noxa_preheat:
                self._revoke_noxa_factory_verification(
                    "preheat_factory_recheck_failed: invalid chainId"
                )
            raise SniperNotReady("dRPC 返回了无效 chainId") from exc
        if actual_chain != chain_id:
            if noxa_preheat:
                self._revoke_noxa_factory_verification(
                    "preheat_factory_recheck_failed: chainId mismatch"
                )
            raise SniperNotReady(f"dRPC 链错误：期望 {chain_id}，实际 {actual_chain}")
        for name, code in (
            (self.quote_symbol, quote_code),
            ("Universal Router", router_code),
            ("Permit2", permit2_code),
            (route_guard_name, route_guard_code),
        ):
            if str(code) in {"", "0x", "0x0"}:
                raise SniperNotReady(f"{name} 在配置链上没有合约代码")
        if noxa_preheat:
            try:
                runtime_hash = self._noxa_runtime_code_hash(noxa_factory_code)
                if runtime_hash.lower() != NOXA_FACTORY_RUNTIME_CODE_HASH.lower():
                    raise SniperNotReady(
                        "NOXA Factory runtime code hash 在 ARM 后已变化"
                    )
                with self._state_lock:
                    if (
                        not self._noxa_factory_confirmed
                        or self._noxa_factory_fingerprint.lower()
                        != self._noxa_expected_factory_fingerprint().lower()
                        or self._noxa_factory_verified_block <= 0
                    ):
                        raise SniperNotReady("NOXA Factory 本 ARM 会话尚未自动验真")
            except SniperNotReady as exc:
                self._revoke_noxa_factory_verification(
                    f"preheat_factory_recheck_failed: {exc}"
                )
                raise
        nonce = _decode_uint(nonce_raw)
        gas_price = max(1, _decode_uint(gas_raw))
        native_balance = _decode_uint(native_raw)
        quote_balance = _decode_uint(quote_balance_raw)
        quote_allowance = _decode_uint(quote_allowance_raw)
        permit_raw = _hex_bytes(str(permit2_allowance_raw or "0x"))
        if len(permit_raw) >= 96:
            permit_amount, permit_expiration, _permit_nonce = decode(
                ["uint160", "uint48", "uint48"], permit_raw[:96]
            )
        else:
            permit_amount, permit_expiration = 0, 0
        if quote_balance < self._amount_in_raw:
            raise SniperNotReady(
                f"{self.wallet_slot} {self.quote_symbol} 不足："
                f"{quote_balance} < {self._amount_in_raw} raw units"
            )
        approval_gas = int(getattr(self.settings, "sniper_approval_gas_limit", 120_000))
        buy_gas = int(getattr(self.settings, "sniper_gas_limit", 800_000))
        approvals_needed = int(quote_allowance != self._session_spend_limit_raw) + int(
            int(permit_amount) != self._session_spend_limit_raw
            or int(permit_expiration) <= int(time.time()) + 60
        )
        native_required = (buy_gas + approvals_needed * approval_gas) * gas_price * 2
        if native_balance < native_required:
            raise SniperNotReady(
                f"{self.wallet_slot} 原生 ETH gas 余额不足：{native_balance} < {native_required} wei"
            )
        sequencer = self._ensure_sequencer()
        try:
            sequencer.preconnect()
        except (OSError, TimeoutError, socket.timeout, http.client.HTTPException) as exc:
            raise SniperNotReady(f"官方 sequencer 预连接失败: {exc}") from exc

        wallet_lock = self._wallet_lock_provider(account.address)
        with wallet_lock:
            with self._state_lock:
                if (
                    not self._armed
                    or session_generation != self._session_generation
                ):
                    raise SniperNotReady("狙击器已停止或 ARM 会话已变化")
                self._account = account
                self._wallet_address = account.address
                self._nonce = nonce
                self._gas_price = gas_price
                self._native_balance_wei = native_balance
                self._quote_balance_raw = quote_balance
            if quote_allowance != self._session_spend_limit_raw:
                self._send_approval(
                    to=self.quote_token,
                    data=encode_erc20_approve(
                        self.permit2,
                        self._session_spend_limit_raw,
                    ),
                    label=f"{self.quote_symbol} → Permit2",
                )
            if (
                int(permit_amount) != self._session_spend_limit_raw
                or int(permit_expiration) <= int(time.time()) + 60
            ):
                expiration = min(
                    MAX_UINT48,
                    int(time.time())
                    + int(getattr(self.settings, "sniper_permit_expiration_seconds", 3_600)),
                )
                self._send_approval(
                    to=self.permit2,
                    data=encode_permit2_approve(
                        self.quote_token,
                        self.router,
                        self._session_spend_limit_raw,
                        expiration,
                    ),
                    label="Permit2 → Universal Router",
                )
            with self._state_lock:
                if (
                    not self._armed
                    or session_generation != self._session_generation
                ):
                    raise SniperNotReady("PREHEAT 期间 ARM 会话已停止或变化")
                self._preheated = True
                self._last_cache_refresh = int(time.time())
                self._warning = (
                    f"LIVE：{self.quote_symbol} → Uniswap "
                    f"{self.profile.route_protocols[0]}；不调用 quote / "
                    "estimateGas / dry-run；minOut 很低时可能几乎收不到币"
                )
                self._error = ""
                self._ready_event.set()
        return self.status()

    def _fee_fields(self) -> dict[str, int]:
        return {
            "type": 2,
            "maxFeePerGas": max(1, int(self._gas_price) * 2),
            "maxPriorityFeePerGas": 0,
        }

    @staticmethod
    def _signed_raw(signed: Any) -> bytes:
        value = getattr(signed, "raw_transaction", getattr(signed, "rawTransaction", None))
        if value is None:
            raise SniperError("eth-account 没有返回 raw transaction")
        return bytes(value)

    def _broadcast(self, raw: bytes, expected_hash: str) -> tuple[str, str]:
        try:
            result = self._ensure_sequencer().send_raw_transaction(raw, expected_hash)
            return result, "official_sequencer"
        except SniperError as direct_error:
            try:
                returned = self._ensure_rpc().send_raw_transaction(raw)
            except (HttpRpcError, SniperError) as fallback_error:
                raise SniperError(
                    f"sequencer 与 dRPC 均提交失败: {direct_error}; {fallback_error}"
                ) from fallback_error
            if returned.lower() != expected_hash.lower():
                raise SniperError("dRPC returned a different transaction hash")
            return returned, "drpc_fallback"

    def _send_approval(self, *, to: str, data: str, label: str) -> str:
        if self._account is None or self._nonce is None:
            raise SniperNotReady("钱包 nonce 尚未预热")
        transaction = {
            "chainId": int(getattr(self.settings, "robinhood_chain_id", 4663)),
            "nonce": int(self._nonce),
            "gas": int(getattr(self.settings, "sniper_approval_gas_limit", 120_000)),
            "to": to_checksum_address(to),
            "value": 0,
            "data": data,
            **self._fee_fields(),
        }
        signed = self._account.sign_transaction(transaction)
        expected = "0x" + bytes(signed.hash).hex()
        raw = self._signed_raw(signed)
        returned, _channel = self._broadcast(raw, expected)
        self._nonce += 1
        with self._state_lock:
            self._native_balance_wei = max(
                0,
                self._native_balance_wei
                - int(transaction["gas"]) * int(transaction["maxFeePerGas"]),
            )
        receipt = self._wait_for_receipt(returned)
        if receipt is None:
            raise SniperNotReady(f"{label} 授权回执超时；为避免 nonce 冲突，已停止预热")
        if int(str(receipt.get("status", "0x0")), 16) != 1:
            raise SniperNotReady(f"{label} 授权交易失败: {returned}")
        return returned

    def _wait_for_receipt(self, tx_hash: str) -> dict[str, Any] | None:
        timeout = int(getattr(self.settings, "receipt_timeout_seconds", 90))
        deadline = time.monotonic() + timeout
        delay = 0.4
        while time.monotonic() < deadline and not self._shutdown.is_set():
            value = self._ensure_rpc().call("eth_getTransactionReceipt", [tx_hash])
            if isinstance(value, dict):
                return value
            if self._shutdown.wait(delay):
                break
            delay = min(5.0, delay * 1.7)
        return None

    def on_post(self, post: SocialPost) -> list[dict[str, Any]]:
        if not self.armed or "x" not in self.signal_sources:
            return []
        monitored = {
            str(item).lower().lstrip("@")
            for item in self.profile.monitored_accounts
        }
        if post.author.lower().lstrip("@") not in monitored or post.is_repost:
            return []
        values = [post.text, *post.expanded_urls]
        if post.event_type == "quote":
            values.extend((post.referenced_text, post.referenced_url))
        tokens = tuple(
            token
            for token in extract_contract_addresses(values)
            if token.lower() not in self._infrastructure_addresses()
        )
        if len(tokens) > 1:
            with self._state_lock:
                self._warning = (
                    f"@{post.author.lstrip('@')} 的帖子包含多个 CA，"
                    "为避免误买已跳过自动执行；可手动确认后提交"
                )
            return []
        if self.profile.platform == "noxa":
            return self._on_noxa_x_post(post, tokens)
        orders: list[dict[str, Any]] = []
        for token in tokens:
            key = f"x:{post.post_id}:{token.lower()}"
            if not self._claim_signal(key):
                continue
            prior_check = getattr(self.store, "has_executed_sniper_token", None)
            if callable(prior_check) and prior_check(token, self.wallet_slot):
                with self._state_lock:
                    self._warning = (
                        f"{token} 已有签名/广播/确认记录，跳过 X 重复信号"
                    )
                continue
            if not self._reserve_session_token(token):
                continue
            try:
                order = self.store.create_sniper_order(
                    token_address=token,
                    source="x",
                    now=int(time.time()),
                    source_post_id=post.post_id,
                    source_author=post.author,
                    wallet_slot=self.wallet_slot,
                    # The storage schema retains its legacy column names. Values
                    # are raw USDG units; metadata makes that unit explicit.
                    amount_in_wei=self._amount_in_raw,
                    min_amount_out_wei=self._min_amount_out_raw,
                    metadata={
                        "source_url": post.url,
                        "event_type": post.event_type,
                        "amount_in_raw": str(self._amount_in_raw),
                        "min_amount_out_raw": str(self._min_amount_out_raw),
                        "quote_token": self.quote_token,
                        "quote_symbol": self.quote_symbol,
                        "quote_decimals": self.quote_decimals,
                        "profile_id": self.profile.profile_id,
                        "chain_id": self.profile.chain_id,
                        "route_protocols": list(self.profile.route_protocols),
                    },
                )
                # INSERT OR IGNORE returns an existing journal row on X backfill.
                # Only a never-signed queued row is safe to resume after restart.
                if str(order.get("status", "queued")) != "queued":
                    continue
                self._enqueue_order(order)
            except Exception:
                self._release_session_token(token)
                raise
            with self._state_lock:
                self._account_signals[post.author.lower().lstrip("@")] = {
                    "last_signal_at_ms": int(time.time() * 1_000),
                    "last_post_id": post.post_id,
                }
            orders.append(order)
        return orders

    def _on_noxa_x_post(
        self,
        post: SocialPost,
        tokens: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        if not tokens:
            return []
        token = tokens[0]
        key = f"noxa-x:{post.post_id}:{token.lower()}"
        if not self._claim_signal(key):
            return []
        now_ms = int(time.time() * 1_000)
        with self._state_lock:
            self._noxa_x_confirmations[token.lower()] = {
                "post_id": post.post_id,
                "author": post.author,
                "url": post.url,
                "seen_at_ms": now_ms,
            }
            self._account_signals[post.author.lower().lstrip("@")] = {
                "last_signal_at_ms": now_ms,
                "last_post_id": post.post_id,
            }
        try:
            order = self.submit_noxa_candidate(
                token,
                confirmation_source="official_x",
            )
        except SniperError as exc:
            with self._state_lock:
                self._warning = (
                    f"@{post.author.lstrip('@')} 已给出 CA；等待已确认 "
                    f"Factory 日志与非 TEST 元数据交叉确认: {exc}"
                )
            return []
        return [order]

    def submit_manual(self, token_address: str) -> dict[str, Any]:
        if "manual" not in self.signal_sources:
            raise SniperNotReady("当前狙击配置档未启用手工 CA 信号源")
        token = normalize_token_address(token_address)
        if token.lower() in self._infrastructure_addresses():
            raise ValueError("该地址是已知基础设施合约，不能作为目标币 CA")
        if not self.armed:
            raise SniperNotReady("狙击器尚未 ARM")
        prior_check = getattr(self.store, "has_executed_sniper_token", None)
        if callable(prior_check) and prior_check(token, self.wallet_slot):
            raise SniperError("该 CA 已有签名/广播/确认/回滚记录，拒绝重复买入")
        if not self._reserve_session_token(token):
            raise SniperError("本次 ARM 会话已经提交过该 CA，拒绝重复买入")
        try:
            order = self.store.create_sniper_order(
                token_address=token,
                source="manual",
                now=int(time.time()),
                wallet_slot=self.wallet_slot,
                amount_in_wei=self._amount_in_raw,
                min_amount_out_wei=self._min_amount_out_raw,
                metadata={
                    "source_url": "",
                    "amount_in_raw": str(self._amount_in_raw),
                    "min_amount_out_raw": str(self._min_amount_out_raw),
                    "quote_token": self.quote_token,
                    "quote_symbol": self.quote_symbol,
                    "quote_decimals": self.quote_decimals,
                    "profile_id": self.profile.profile_id,
                    "chain_id": self.profile.chain_id,
                    "route_protocols": list(self.profile.route_protocols),
                },
            )
            self._enqueue_order(order)
            return order
        except Exception:
            self._release_session_token(token)
            raise

    def _on_noxa_api_items(
        self,
        items: tuple[dict[str, Any], ...],
    ) -> None:
        changed = False
        with self._state_lock:
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                try:
                    token = normalize_token_address(str(raw.get("token", "")))
                except ValueError:
                    continue
                name = str(raw.get("name", "") or "")
                symbol = str(raw.get("symbol", "") or "")
                api_metadata = {
                    "name": name,
                    "symbol": symbol,
                    "description": str(raw.get("description", "") or ""),
                }
                current = next(
                    (
                        item
                        for item in reversed(self._noxa_candidates)
                        if str(item.get("token_address", "")).lower()
                        == token.lower()
                    ),
                    None,
                )
                if current is None:
                    created = int(raw.get("createdTs", 0) or 0)
                    current = {
                        "token_address": token,
                        "name": name,
                        "symbol": symbol,
                        "classification": (
                            "test"
                            if self._noxa_metadata_is_test(api_metadata)
                            else "candidate"
                        ),
                        "classification_reasons": ["official_api_only"],
                        "execution_eligible": False,
                        "blocked_reason": "仅 API 发现；必须等待已确认 Factory 的链上事件",
                        "factory_address": "",
                        "factory_epoch": 0,
                        "factory_confirmed_at_detection": False,
                        "deployer_address": str(raw.get("deployer", "") or ""),
                        "tx_hash": "",
                        "log_index": 0,
                        "block_number": 0,
                        "pool_address": str(raw.get("pool", "") or ""),
                        "position_id": "",
                        "initial_buy_amount": "",
                        "protocol": "v3",
                        "quote_symbol": "WETH",
                        "fee_bps": 100,
                        "fee": int(raw.get("poolFee", 10_000) or 10_000),
                        "detected_at_ms": created * 1_000,
                        "confirmed_at_ms": 0,
                        "source": "official_api",
                    }
                    self._noxa_candidates.append(current)
                    changed = True
                else:
                    before = (
                        current.get("name"),
                        current.get("symbol"),
                        current.get("api_seen"),
                        current.get("classification"),
                    )
                    if not current.get("name"):
                        current["name"] = name
                    if not current.get("symbol"):
                        current["symbol"] = symbol
                    current["api_seen"] = True
                    current["api_source"] = str(raw.get("source", "") or "")
                    if self._noxa_metadata_is_test(api_metadata):
                        current["classification"] = "test"
                        current["classification_reasons"] = [
                            "explicit_test_marker_in_official_api"
                        ]
                        current["execution_eligible"] = False
                        current["blocked_reason"] = "官方 API 元数据含 TEST/DEMO 标记"
                    after = (
                        current.get("name"),
                        current.get("symbol"),
                        current.get("api_seen"),
                        current.get("classification"),
                    )
                    changed = changed or before != after
            self._noxa_candidates = sorted(
                self._noxa_candidates,
                key=lambda item: int(item.get("detected_at_ms", 0) or 0),
            )[-20:]
        if changed:
            self._persist_noxa_launch_watch()

    def _on_noxa_launch_event(self, event: NoxaLaunchEvent) -> None:
        try:
            self._noxa_event_queue.put_nowait(event)
        except queue.Full:
            with self._state_lock:
                self._warning = "NOXA 发现队列已满；已丢弃一个只读候选事件"

    def _ensure_noxa_worker(self) -> None:
        if self._noxa_worker and self._noxa_worker.is_alive():
            return
        self._noxa_worker = threading.Thread(
            target=self._run_noxa_worker,
            name="sniper-noxa-discovery",
            daemon=True,
        )
        self._noxa_worker.start()

    def _run_noxa_worker(self) -> None:
        while not self._shutdown.is_set():
            try:
                event = self._noxa_event_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._process_noxa_event(event)
            except (HttpRpcError, SniperError, ValueError, TypeError) as exc:
                with self._state_lock:
                    self._warning = f"NOXA 候选元数据补全失败；仍保持只观察: {exc}"
            finally:
                self._noxa_event_queue.task_done()

    @staticmethod
    def _noxa_metadata_is_test(metadata: dict[str, Any]) -> bool:
        values = (
            str(metadata.get("name", "")),
            str(metadata.get("symbol", "")),
            str(metadata.get("description", "")),
        )
        marker = re.compile(r"test|testing|demo|mock|sandbox|devnet", re.IGNORECASE)
        return any(marker.search(value) for value in values if value)

    def _persist_noxa_launch_watch(self) -> None:
        with self._state_lock:
            payload = {
                "locked_token": self._noxa_locked_token,
                "candidates": [dict(item) for item in self._noxa_candidates[-20:]],
            }
        self.store.set_runtime("sniper_noxa_launch_watch_v1", payload)

    def _process_noxa_event(self, event: NoxaLaunchEvent) -> None:
        factory = normalize_token_address(event.factory_address)
        token = normalize_token_address(event.token_address)
        pool = normalize_token_address(event.pool_address)
        if factory.lower() != self.noxa_factory.lower():
            return
        detected_at_ms = int(event.detected_at_ms or int(time.time() * 1_000))
        event_block = int(event.block_number)
        with self._state_lock:
            verified_block = self._noxa_factory_verified_block
            factory_fingerprint = self._noxa_factory_fingerprint
            confirmed_at_detection = bool(
                self._noxa_factory_confirmed
                and factory_fingerprint
                and event_block > verified_block > 0
            )
            factory_epoch = self._noxa_factory_epoch
            locked = self._noxa_locked_token
        candidate: dict[str, Any] = {
            "token_address": token,
            "name": "",
            "symbol": "",
            "classification": "candidate",
            "classification_reasons": [
                "launch_metadata_pending",
                "confirmed_factory_log"
                if confirmed_at_detection
                else "candidate_factory_log",
            ],
            "execution_eligible": False,
            "blocked_reason": (
                "首币锁已占用"
                if locked
                else "正在核对 launchToken 元数据"
                if confirmed_at_detection
                else "Factory 尚未自动验真或事件未越过验证区块屏障"
            ),
            "factory_address": factory,
            "factory_epoch": factory_epoch,
            "factory_confirmed_at_detection": confirmed_at_detection,
            "factory_fingerprint": factory_fingerprint,
            "factory_verified_block": verified_block,
            "deployer_address": normalize_token_address(event.deployer_address),
            "tx_hash": str(event.transaction_hash or ""),
            "log_index": int(event.log_index),
            "block_number": event_block,
            "pool_address": pool,
            "position_id": str(event.position_id),
            "initial_buy_amount": str(event.initial_buy_amount),
            "protocol": "v3",
            "quote_symbol": "WETH",
            "fee_bps": int(getattr(self.settings, "sniper_noxa_v3_fee", 10_000)) // 100,
            "fee": int(getattr(self.settings, "sniper_noxa_v3_fee", 10_000)),
            "detected_at_ms": detected_at_ms,
            "confirmed_at_ms": 0,
            "source": "factory_log",
        }
        with self._state_lock:
            self._noxa_candidates = [
                item
                for item in self._noxa_candidates
                if not (
                    str(item.get("token_address", "")).lower() == token.lower()
                    and str(item.get("tx_hash", "")).lower()
                    == str(event.transaction_hash or "").lower()
                    and int(item.get("log_index", 0) or 0) == int(event.log_index)
                )
            ]
            self._noxa_candidates.append(candidate)
            self._noxa_candidates = self._noxa_candidates[-20:]
        self.pool_index.add(
            PoolRoute(
                kind="v3",
                token=token,
                pool_address=pool,
                fee=int(getattr(self.settings, "sniper_noxa_v3_fee", 10_000)),
                tick_spacing=200,
                block_number=int(event.block_number),
                source="noxa_factory",
                discovered_at=max(1, detected_at_ms // 1_000),
            )
        )
        self._persist_noxa_launch_watch()

        metadata: dict[str, Any] = {}
        if event.transaction_hash:
            transaction = self._ensure_rpc().call(
                "eth_getTransactionByHash",
                [event.transaction_hash],
            )
            if isinstance(transaction, dict):
                decoded = decode_noxa_launch_input(
                    str(transaction.get("input", "") or "")
                )
                if isinstance(decoded, dict):
                    metadata = decoded
        with self._state_lock:
            current = next(
                (
                    item
                    for item in reversed(self._noxa_candidates)
                    if str(item.get("token_address", "")).lower() == token.lower()
                    and str(item.get("tx_hash", "")).lower()
                    == str(event.transaction_hash or "").lower()
                    and int(item.get("log_index", 0) or 0) == int(event.log_index)
                ),
                None,
            )
            if current is None:
                return
            current["name"] = str(metadata.get("name", "") or "")
            current["symbol"] = str(metadata.get("symbol", "") or "")
            if self._noxa_metadata_is_test(metadata):
                current["classification"] = "test"
                current["classification_reasons"] = [
                    "explicit_test_marker_in_launch_metadata"
                ]
                current["execution_eligible"] = False
                current["blocked_reason"] = "启动元数据含明确 TEST/DEMO 标记；不会自动买入"
            elif metadata.get("name") or metadata.get("symbol"):
                current["classification_reasons"] = [
                    "launch_metadata_checked",
                    "confirmed_factory_log"
                    if bool(current.get("factory_confirmed_at_detection"))
                    else "candidate_factory_log",
                ]
                eligible = bool(
                    current.get("factory_confirmed_at_detection")
                    and self._noxa_factory_confirmed
                    and int(current.get("factory_epoch", 0) or 0)
                    == self._noxa_factory_epoch
                    and str(current.get("factory_fingerprint", "")).lower()
                    == self._noxa_factory_fingerprint.lower()
                    and int(current.get("factory_verified_block", 0) or 0)
                    == self._noxa_factory_verified_block
                    and int(current.get("block_number", 0) or 0)
                    > self._noxa_factory_verified_block
                    and not self._noxa_locked_token
                )
                current["execution_eligible"] = eligible
                current["blocked_reason"] = (
                    ""
                    if eligible
                    else "Factory 未确认、epoch 已变化或首币锁已占用"
                )
            else:
                current["classification_reasons"] = [
                    "launch_metadata_unavailable"
                ]
                current["execution_eligible"] = False
                current["blocked_reason"] = "启动元数据不完整；fail-closed"
        self._persist_noxa_launch_watch()
        self._try_pending_noxa_x(token)

    def _try_pending_noxa_x(self, token: str) -> None:
        key = token.lower()
        now_ms = int(time.time() * 1_000)
        with self._state_lock:
            confirmation = self._noxa_x_confirmations.get(key)
            if not confirmation:
                return
            if now_ms - int(confirmation.get("seen_at_ms", 0) or 0) > 15 * 60_000:
                self._noxa_x_confirmations.pop(key, None)
                return
            candidate = next(
                (
                    item
                    for item in reversed(self._noxa_candidates)
                    if str(item.get("token_address", "")).lower() == key
                ),
                None,
            )
            if not candidate or not bool(candidate.get("execution_eligible")):
                return
        try:
            self.submit_noxa_candidate(
                token,
                confirmation_source="official_x",
            )
        except SniperError as exc:
            with self._state_lock:
                self._warning = f"NOXA 官方 X 交叉确认未进入队列: {exc}"

    def submit_noxa_candidate(
        self,
        token_address: str,
        *,
        confirmation_source: str = "operator",
    ) -> dict[str, Any]:
        token = normalize_token_address(token_address)
        lock_claimed = False
        with self._state_lock:
            if self.profile.platform != "noxa":
                raise SniperNotReady("请先切换到 NOXA · WETH / v3 配置档")
            if (
                not self._noxa_factory_confirmed
                or not self._noxa_factory_fingerprint
                or self._noxa_factory_verified_block <= 0
            ):
                raise SniperNotReady("NOXA Factory 本 ARM 会话尚未自动验真")
            if not self._armed:
                raise SniperNotReady("狙击器尚未 ARM")
            candidate = next(
                (
                    dict(item)
                    for item in reversed(self._noxa_candidates)
                    if str(item.get("token_address", "")).lower() == token.lower()
                ),
                None,
            )
            if candidate is None:
                raise SniperNotReady("该 CA 不在 NOXA Factory 实时候选中")
            if str(candidate.get("classification", "")) == "test":
                raise SniperNotReady("该候选被后端判定为 TEST；自动入口拒绝执行")
            if not bool(candidate.get("execution_eligible")):
                raise SniperNotReady(
                    str(candidate.get("blocked_reason", "") or "候选尚未通过执行门禁")
                )
            if not bool(candidate.get("factory_confirmed_at_detection")):
                raise SniperNotReady("该事件发生在 Factory 确认之前，只观察不补买")
            if int(candidate.get("factory_epoch", 0) or 0) != self._noxa_factory_epoch:
                raise SniperNotReady("该候选属于旧 Factory 确认 epoch")
            if (
                str(candidate.get("factory_fingerprint", "")).lower()
                != self._noxa_factory_fingerprint.lower()
                or int(candidate.get("factory_verified_block", 0) or 0)
                != self._noxa_factory_verified_block
                or int(candidate.get("block_number", 0) or 0)
                <= self._noxa_factory_verified_block
            ):
                raise SniperNotReady("该候选不属于当前 Factory 验真区块屏障")
            if self._noxa_locked_token and self._noxa_locked_token.lower() != token.lower():
                raise SniperNotReady("本次 ARM 的 NOXA 首币锁已被其他 CA 占用")
            # Claim the first-token lock inside the same critical section as all
            # eligibility checks; two different CAs cannot both pass the gate.
            if not self._noxa_locked_token:
                self._noxa_locked_token = token
                lock_claimed = True
            x_confirmation = dict(
                self._noxa_x_confirmations.get(token.lower(), {})
            )
            candidate["confirmation_source"] = str(
                confirmation_source or "operator"
            )
            if x_confirmation:
                candidate["x_confirmation"] = x_confirmation
        try:
            prior_check = getattr(self.store, "has_executed_sniper_token", None)
            if callable(prior_check) and prior_check(token, self.wallet_slot):
                raise SniperError("该 CA 已有签名/广播/确认记录，拒绝重复买入")
            if not self._reserve_session_token(token):
                raise SniperError("本次 ARM 会话已经提交过该 CA")
            order = self.store.create_sniper_order(
                token_address=token,
                source="noxa",
                now=int(time.time()),
                source_post_id=(
                    f"{candidate.get('tx_hash', '')}:{candidate.get('log_index', 0)}"
                ),
                source_author=str(candidate.get("deployer_address", "")),
                idempotency_key=(
                    f"noxa:{self.profile.chain_id}:{self.noxa_factory.lower()}:"
                    f"{token.lower()}"
                ),
                wallet_slot=self.wallet_slot,
                amount_in_wei=self._amount_in_raw,
                min_amount_out_wei=self._min_amount_out_raw,
                metadata={
                    **candidate,
                    "amount_in_raw": str(self._amount_in_raw),
                    "min_amount_out_raw": str(self._min_amount_out_raw),
                    "quote_token": self.quote_token,
                    "quote_symbol": self.quote_symbol,
                    "quote_decimals": self.quote_decimals,
                    "profile_id": self.profile.profile_id,
                    "chain_id": self.profile.chain_id,
                    "route_protocols": list(self.profile.route_protocols),
                },
            )
            if str(order.get("status", "queued")) != "queued":
                raise SniperError("该 NOXA 首币已有不可重放的执行记录")
            with self._state_lock:
                self._noxa_locked_token = token
                self._noxa_x_confirmations.pop(token.lower(), None)
                for item in self._noxa_candidates:
                    if str(item.get("token_address", "")).lower() == token.lower():
                        item["classification"] = "confirmed"
                        item["execution_eligible"] = False
                        item["blocked_reason"] = "已锁定并进入真实执行队列"
                        item["confirmed_at_ms"] = int(time.time() * 1_000)
            self._persist_noxa_launch_watch()
            self._enqueue_order(order)
            return order
        except Exception:
            self._release_session_token(token)
            if lock_claimed:
                with self._state_lock:
                    if self._noxa_locked_token.lower() == token.lower():
                        self._noxa_locked_token = ""
            raise

    def _reserve_session_token(self, token: str) -> bool:
        key = token.lower()
        with self._state_lock:
            if not self._armed or key in self._session_tokens:
                return False
            self._session_tokens.add(key)
            return True

    def _release_session_token(self, token: str) -> None:
        with self._state_lock:
            self._session_tokens.discard(token.lower())

    def _infrastructure_addresses(self) -> set[str]:
        return {
            item.lower()
            for item in (
                ZERO_ADDRESS,
                self.quote_token,
                self.weth_token,
                self.router,
                self.permit2,
                self.v2_factory,
                self.v3_factory,
                self.v4_pool_manager,
                self.v4_state_view,
                self.noxa_factory,
                NOXA_DISABLED_FACTORY_ADDRESS,
            )
        }

    def _claim_signal(self, value: str) -> bool:
        with self._state_lock:
            if value in self._seen_signals:
                return False
            self._seen_signals.add(value)
            if len(self._seen_signals) > 2_000:
                self._seen_signals = set(list(self._seen_signals)[-1_000:])
            return True

    def _enqueue_order(self, order: dict[str, Any]) -> None:
        with self._state_lock:
            payload = {
                **dict(order),
                "_session_generation": self._session_generation,
            }
        try:
            self._queue.put_nowait(payload)
        except queue.Full as exc:
            self.store.update_sniper_order(
                int(order["order_id"]),
                status="failed",
                now=int(time.time()),
                error="执行队列已满",
            )
            raise SniperError("执行队列已满") from exc

    def _run_worker(self) -> None:
        while not self._shutdown.is_set():
            try:
                order = self._queue.get(timeout=0.5)
            except queue.Empty:
                self._refresh_cache_if_due()
                continue
            if order.get("shutdown"):
                break
            try:
                self._process_order(order)
            except Exception as exc:  # Keep the executor alive after one bad route/tx.
                order_id = int(order.get("order_id", 0) or 0)
                if order_id:
                    self.store.update_sniper_order(
                        order_id,
                        status="failed",
                        now=int(time.time()),
                        error=str(exc),
                    )
                with self._state_lock:
                    self._error = str(exc)
                    self._last_attempt = {
                        "order_id": order_id,
                        "token_address": str(order.get("token_address", "")),
                        "status": "failed",
                        "error": str(exc),
                        "finished_at": int(time.time()),
                    }
            finally:
                self._queue.task_done()

    def _refresh_cache_if_due(self) -> None:
        with self._state_lock:
            armed = self._armed
            if not armed or not self._preheated or not self._wallet_address:
                should_refresh = False
            else:
                should_refresh = True
            if not should_refresh:
                address = ""
            else:
                interval = int(getattr(self.settings, "sniper_nonce_refresh_seconds", 15))
                if int(time.time()) - self._last_cache_refresh < interval:
                    should_refresh = False
                address = self._wallet_address
        if armed:
            self.pool_watcher.start()
            if "noxa" in self.signal_sources:
                self.noxa_watcher.start()
                self.noxa_api_watcher.start()
        if not should_refresh:
            return
        try:
            nonce_raw, gas_raw = self._ensure_rpc().batch_call(
                [
                    ("eth_getTransactionCount", [address, "pending"]),
                    ("eth_gasPrice", []),
                ]
            )
        except HttpRpcError as exc:
            with self._state_lock:
                self._warning = f"nonce/gas 缓存刷新失败，保留旧值: {exc}"
            return
        with self._state_lock:
            chain_nonce = _decode_uint(nonce_raw)
            if self._nonce is None or chain_nonce > self._nonce:
                self._nonce = chain_nonce
            self._gas_price = max(1, _decode_uint(gas_raw))
            self._last_cache_refresh = int(time.time())

    def _backfill_v4_routes(self, token: str) -> None:
        # A live subscription only sees future Initialize events. On a cache miss,
        # backfill a bounded recent window using two filters in one paced batch so
        # a manually pasted CA (or a brief WSS disconnect) can recover its PoolKey.
        rpc = self._ensure_rpc()
        latest = _decode_uint(rpc.call("eth_blockNumber", []))
        backfill_blocks = max(
            1,
            int(getattr(self.settings, "sniper_v4_backfill_blocks", 5_000)),
        )
        from_block = max(0, latest - backfill_blocks)
        common_filter = {
            "address": self.v4_pool_manager,
            "fromBlock": hex(from_block),
            "toBlock": hex(latest),
        }
        quote_topic = _address_topic(self.quote_token)
        token_topic = _address_topic(token)
        results = rpc.batch_call(
            [
                (
                    "eth_getLogs",
                    [
                        {
                            **common_filter,
                            "topics": [
                                INITIALIZE_TOPIC,
                                None,
                                quote_topic,
                                token_topic,
                            ],
                        }
                    ],
                ),
                (
                    "eth_getLogs",
                    [
                        {
                            **common_filter,
                            "topics": [
                                INITIALIZE_TOPIC,
                                None,
                                token_topic,
                                quote_topic,
                            ],
                        }
                    ],
                ),
            ]
        )
        for logs in results:
            if not isinstance(logs, list):
                continue
            for value in logs:
                if not isinstance(value, dict) or value.get("removed"):
                    continue
                route = parse_pool_log(
                    value,
                    weth=self.quote_token,
                    v2_factory=self.v2_factory,
                    v3_factory=self.v3_factory,
                    v4_pool_manager=self.v4_pool_manager,
                )
                if route is not None and route.kind == "v4":
                    self.pool_index.add(route)

    def _choose_liquid_v4_route(self, token: str) -> PoolRoute | None:
        routes = [
            route
            for route in self.pool_index.routes(token, kind="v4")
            if route.pool_id
        ]
        if not routes:
            return None
        results = self._ensure_rpc().batch_call(
            [
                self._eth_call(
                    self.v4_state_view,
                    encode_v4_get_liquidity(route.pool_id),
                )
                for route in routes
            ]
        )
        checked: list[PoolRoute] = []
        now = int(time.time())
        for route, result in zip(routes, results):
            liquidity = _decode_uint(result)
            updated = replace(
                route,
                active_liquidity=liquidity,
                liquidity_checked_at=now,
            )
            self.pool_index.add(updated, notify=False)
            if liquidity > 0:
                checked.append(updated)
        if not checked:
            return None
        return max(
            checked,
            key=lambda route: (
                route.active_liquidity,
                route.block_number,
                route.discovered_at,
            ),
        )

    def _backfill_v3_route(self, token: str) -> None:
        fee = int(getattr(self.settings, "sniper_noxa_v3_fee", 10_000))
        result = self._ensure_rpc().call(
            "eth_call",
            [
                {
                    "to": self.v3_factory,
                    "data": encode_v3_get_pool(self.quote_token, token, fee),
                },
                "latest",
            ],
        )
        pool = _decode_return_address(result)
        if pool.lower() == ZERO_ADDRESS:
            return
        code, liquidity_raw = self._ensure_rpc().batch_call(
            [
                ("eth_getCode", [pool, "latest"]),
                self._eth_call(pool, _hex_data(_selector("liquidity()"))),
            ]
        )
        liquidity = _decode_uint(liquidity_raw)
        if str(code) in {"", "0x", "0x0"} or liquidity <= 0:
            return
        self.pool_index.add(
            PoolRoute(
                kind="v3",
                token=token,
                pool_address=pool,
                fee=fee,
                tick_spacing=200,
                source="v3_factory_getPool",
                discovered_at=int(time.time()),
                active_liquidity=liquidity,
                liquidity_checked_at=int(time.time()),
            )
        )

    def _choose_liquid_v3_route(self, token: str) -> PoolRoute | None:
        fee = int(getattr(self.settings, "sniper_noxa_v3_fee", 10_000))
        routes = [
            route
            for route in self.pool_index.routes(token, kind="v3")
            if route.fee == fee
        ]
        if not routes:
            return None
        factory_result = self._ensure_rpc().call(
            "eth_call",
            [
                {
                    "to": self.v3_factory,
                    "data": encode_v3_get_pool(self.quote_token, token, fee),
                },
                "latest",
            ],
        )
        expected_pool = _decode_return_address(factory_result)
        matching = [
            route
            for route in routes
            if route.pool_address.lower() == expected_pool.lower()
            and expected_pool.lower() != ZERO_ADDRESS
        ]
        if not matching:
            return None
        route = max(
            matching,
            key=lambda item: (item.block_number, item.discovered_at),
        )
        code, liquidity_raw = self._ensure_rpc().batch_call(
            [
                ("eth_getCode", [expected_pool, "latest"]),
                self._eth_call(
                    expected_pool,
                    _hex_data(_selector("liquidity()")),
                ),
            ]
        )
        liquidity = _decode_uint(liquidity_raw)
        updated = replace(
            route,
            active_liquidity=liquidity,
            liquidity_checked_at=int(time.time()),
        )
        self.pool_index.add(updated, notify=False)
        if str(code) in {"", "0x", "0x0"} or liquidity <= 0:
            return None
        return updated

    def _resolve_route(self, token: str) -> PoolRoute:
        self.pool_watcher.start()
        timeout = float(getattr(self.settings, "sniper_route_wait_seconds", 15))
        deadline = time.monotonic() + max(0.0, timeout)
        backfilled = False
        protocol = self.profile.route_protocols[0]
        while True:
            version = self.pool_index.version(token)
            route = (
                self._choose_liquid_v3_route(token)
                if protocol == "v3"
                else self._choose_liquid_v4_route(token)
            )
            if route is not None:
                return route
            if not backfilled:
                if protocol == "v3":
                    self._backfill_v3_route(token)
                else:
                    self._backfill_v4_routes(token)
                backfilled = True
                continue
            current_version = self.pool_index.version(token)
            if current_version != version:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self.pool_index.wait_for_change(
                token,
                current_version,
                remaining,
            ):
                break
        if protocol == "v3":
            raise SniperRouteNotFound(
                f"没有发现经 Factory.getPool 校验且 liquidity > 0 的 "
                f"Uniswap v3 / {self.quote_symbol} / fee 10000 池"
            )
        raise SniperRouteNotFound(
            f"没有发现具备 active liquidity 的 Uniswap v4 / "
            f"{self.quote_symbol} PoolKey；拒绝空池或未知协议"
        )

    def _encode_swap(self, token: str, route: PoolRoute, deadline: int) -> str:
        if route.kind == "v3" and self.profile.route_protocols == ("v3",):
            return encode_universal_router_v3(
                recipient=self._wallet_address,
                weth=self.quote_token,
                token=token,
                fee=route.fee,
                amount_in=self._amount_in_raw,
                min_amount_out=self._min_amount_out_raw,
                deadline=deadline,
            )
        if route.kind != "v4":
            raise SniperRouteNotFound(
                f"只允许 Uniswap v4 / {self.quote_symbol}，收到 {route.kind} 路由"
            )
        return encode_universal_router_v4(
            recipient=self._wallet_address,
            # The encoder's historical parameter name is generic ERC-20 input.
            weth=self.quote_token,
            token=token,
            amount_in=self._amount_in_raw,
            min_amount_out=self._min_amount_out_raw,
            deadline=deadline,
            fee=route.fee,
            tick_spacing=route.tick_spacing,
            hooks=route.hooks,
        )

    def _stage(
        self,
        stages: list[dict[str, Any]],
        name: str,
        started: float,
    ) -> None:
        stages.append(
            {
                "name": name,
                "elapsed_ms": round((time.perf_counter() - started) * 1_000, 2),
            }
        )
        with self._state_lock:
            self._latency_stages = list(stages)

    def _assert_noxa_order_current(
        self,
        order: dict[str, Any],
        token: str,
    ) -> None:
        if str(order.get("source", "")).lower() != "noxa":
            return
        metadata = order.get("metadata", {})
        metadata = metadata if isinstance(metadata, dict) else {}
        with self._state_lock:
            if self.profile.platform != "noxa":
                raise SniperNotReady("NOXA 订单不能在其他配置档执行")
            if not self._noxa_factory_confirmed:
                raise SniperNotReady("签名前 NOXA Factory 确认已撤销")
            if str(metadata.get("factory_address", "")).lower() != self.noxa_factory.lower():
                raise SniperNotReady("NOXA 订单 Factory 与当前候选不一致")
            if int(metadata.get("factory_epoch", 0) or 0) != self._noxa_factory_epoch:
                raise SniperNotReady("签名前 NOXA Factory epoch 已变化")
            if (
                not self._noxa_factory_fingerprint
                or str(metadata.get("factory_fingerprint", "")).lower()
                != self._noxa_factory_fingerprint.lower()
            ):
                raise SniperNotReady("签名前 NOXA Factory fingerprint 已变化")
            if (
                int(metadata.get("factory_verified_block", 0) or 0)
                != self._noxa_factory_verified_block
                or int(metadata.get("block_number", 0) or 0)
                <= self._noxa_factory_verified_block
            ):
                raise SniperNotReady("签名前 NOXA Factory 验证区块屏障已变化")
            if self._noxa_locked_token.lower() != token.lower():
                raise SniperNotReady("签名前 NOXA 首币锁已变化")

    def _reserve_broadcast_accounting(
        self,
        *,
        nonce: int,
        accounting: dict[str, Any],
    ) -> None:
        amount_in_raw = max(0, int(accounting.get("amount_in_raw", 0) or 0))
        gas_reserved_wei = max(
            0,
            int(accounting.get("gas_reserved_wei", 0) or 0),
        )
        with self._state_lock:
            self._nonce = int(nonce) + 1
            self._session_spent_raw += amount_in_raw
            self._quote_balance_raw = max(
                0,
                self._quote_balance_raw - amount_in_raw,
            )
            self._native_balance_wei = max(
                0,
                self._native_balance_wei - gas_reserved_wei,
            )

    @staticmethod
    def _receipt_quantity(value: Any) -> int | None:
        if value is None or value == "":
            return None
        if isinstance(value, int):
            return max(0, value)
        text = str(value).strip()
        try:
            return max(0, int(text, 16 if text.lower().startswith("0x") else 10))
        except ValueError:
            return None

    def _process_order(self, order: dict[str, Any]) -> None:
        started = time.perf_counter()
        stages: list[dict[str, Any]] = []
        order_id = int(order["order_id"])
        token = normalize_token_address(str(order["token_address"]))
        self._assert_noxa_order_current(order, token)
        try:
            order_generation = int(order.get("_session_generation", -1))
        except (TypeError, ValueError):
            order_generation = -1
        while True:
            with self._state_lock:
                if not self._armed or order_generation != self._session_generation:
                    raise SniperNotReady("订单所属 ARM 会话已停止或变化")
                if self._preheated and self._account is not None:
                    break
            if self._shutdown.is_set():
                raise SniperNotReady("狙击执行器正在关闭")
            self._ready_event.wait(0.1)
        with self._state_lock:
            if not self._armed or not self._preheated or self._account is None:
                raise SniperNotReady("信号到达时狙击器尚未完成 PREHEAT")
            if order_generation != self._session_generation:
                raise SniperNotReady("订单属于已停止的旧 ARM 会话，拒绝跨会话执行")
            if (
                self._session_spent_raw + self._amount_in_raw
                > self._session_spend_limit_raw
            ):
                raise SniperNotReady(
                    f"本次 ARM 会话的 {self.quote_symbol} 硬上限已用完"
                )
            if self._quote_balance_raw < self._amount_in_raw:
                raise SniperNotReady(
                    f"缓存的 {self.quote_symbol} 余额不足："
                    f"{self._quote_balance_raw} < {self._amount_in_raw} raw units"
                )
            gas_reserve = (
                int(getattr(self.settings, "sniper_gas_limit", 800_000))
                * max(1, int(self._gas_price) * 2)
            )
            if self._native_balance_wei < gas_reserve:
                raise SniperNotReady(
                    "缓存的原生 ETH gas 余额不足；请 STOP 后重新 PREHEAT"
                )
        self._stage(stages, "signal_received", started)
        route = self._resolve_route(token)
        self._stage(stages, "pool_found", started)
        wallet_lock = self._wallet_lock_provider(self._wallet_address)
        with wallet_lock:
            with self._state_lock:
                if not self._armed or not self._preheated or self._nonce is None:
                    raise SniperNotReady("签名前狙击器已停止或 nonce 缓存失效")
                if order_generation != self._session_generation:
                    raise SniperNotReady("签名前 ARM 会话已变化，拒绝执行旧订单")
                self._assert_noxa_order_current(order, token)
                nonce = int(self._nonce)
                account = self._account
                deadline = int(time.time()) + int(
                    getattr(self.settings, "sniper_transaction_deadline_seconds", 60)
                )
                data = self._encode_swap(token, route, deadline)
                transaction = {
                    "chainId": int(getattr(self.settings, "robinhood_chain_id", 4663)),
                    "nonce": nonce,
                    "gas": int(getattr(self.settings, "sniper_gas_limit", 800_000)),
                    "to": self.router,
                    "value": 0,
                    "data": data,
                    **self._fee_fields(),
                }
                accounting_reservation = {
                    "session_generation": order_generation,
                    "source": str(order.get("source", "")).lower(),
                    "token_address": token,
                    "wallet_slot": self.wallet_slot,
                    "profile_id": self.profile.profile_id,
                    "quote_token": self.quote_token,
                    "amount_in_raw": int(self._amount_in_raw),
                    "gas_reserved_wei": int(transaction["gas"])
                    * int(transaction["maxFeePerGas"]),
                    "factory_fingerprint": self._noxa_factory_fingerprint,
                    "quote_balance_before_raw": int(self._quote_balance_raw),
                    "session_spent_before_raw": int(self._session_spent_raw),
                }
                self._stage(stages, "tx_built", started)
            signed = account.sign_transaction(transaction)
            raw = self._signed_raw(signed)
            expected_hash = "0x" + bytes(signed.hash).hex()
            self._stage(stages, "tx_signed", started)
            self.store.update_sniper_order(
                order_id,
                status="signed",
                now=int(time.time()),
                pool_address=route.pool_address,
                pool_kind=route.kind,
                router_address=self.router,
                nonce=nonce,
                tx_hash=expected_hash,
                metadata={
                    "route": route.public_dict(),
                    "deadline": deadline,
                    "gas_limit": transaction["gas"],
                    "max_fee_per_gas": transaction["maxFeePerGas"],
                    "dry_run": False,
                    "quote_called": False,
                    "estimate_gas_called": False,
                    "amount_in_raw": str(self._amount_in_raw),
                    "min_amount_out_raw": str(self._min_amount_out_raw),
                    "quote_token": self.quote_token,
                    "quote_symbol": self.quote_symbol,
                    "quote_decimals": self.quote_decimals,
                    "profile_id": self.profile.profile_id,
                    "chain_id": self.profile.chain_id,
                    "protocol": route.kind,
                    "accounting_reservation": dict(accounting_reservation),
                },
            )
            try:
                tx_hash, broadcast_channel = self._broadcast(raw, expected_hash)
            except SniperError as exc:
                # A transport timeout can be ambiguous. Reserve the nonce and monitor the
                # deterministic hash instead of risking a different same-nonce candidate.
                self._reserve_broadcast_accounting(
                    nonce=nonce,
                    accounting=accounting_reservation,
                )
                self.store.update_sniper_order(
                    order_id,
                    status="broadcast_unknown",
                    now=int(time.time()),
                    tx_hash=expected_hash,
                    error="广播响应不确定；已保留 nonce 并继续查回执",
                )
                threading.Thread(
                    target=self._monitor_receipt,
                    args=(
                        order_id,
                        expected_hash,
                        started,
                        dict(accounting_reservation),
                    ),
                    name=f"sniper-receipt-{order_id}",
                    daemon=True,
                ).start()
                with self._state_lock:
                    self._last_attempt = {
                        "order_id": order_id,
                        "token_address": token,
                        "source": str(order.get("source", "")),
                        "source_handle": str(order.get("source_author", "")),
                        "amount_in_raw": str(self._amount_in_raw),
                        "quote_symbol": self.quote_symbol,
                        "status": "broadcast_unknown",
                        "tx_hash": expected_hash,
                        "pool_kind": route.kind,
                        "pool_address": route.pool_address,
                        "router_address": self.router,
                        "nonce": str(nonce),
                        "error": str(exc),
                        "latency_stages": list(stages),
                        "updated_at": int(time.time()),
                    }
                    self._error = str(exc)
                return
            self._reserve_broadcast_accounting(
                nonce=nonce,
                accounting=accounting_reservation,
            )
        self._stage(stages, "rpc_accepted", started)
        self.store.update_sniper_order(
            order_id,
            status="broadcasting",
            now=int(time.time()),
            tx_hash=tx_hash,
            metadata={"broadcast_channel": broadcast_channel, "latency_stages": stages},
        )
        with self._state_lock:
            self._last_attempt = {
                "order_id": order_id,
                "token_address": token,
                "source": str(order.get("source", "")),
                "source_handle": str(order.get("source_author", "")),
                "amount_in_raw": str(self._amount_in_raw),
                "quote_symbol": self.quote_symbol,
                "status": "broadcasting",
                "tx_hash": tx_hash,
                "pool_kind": route.kind,
                "pool_address": route.pool_address,
                "router_address": self.router,
                "nonce": str(nonce),
                "route": route.public_dict(),
                "broadcast_channel": broadcast_channel,
                "elapsed_ms": round((time.perf_counter() - started) * 1_000, 2),
                "latency_stages": list(stages),
                "updated_at": int(time.time()),
            }
            self._error = ""
        threading.Thread(
            target=self._monitor_receipt,
            args=(order_id, tx_hash, started, dict(accounting_reservation)),
            name=f"sniper-receipt-{order_id}",
            daemon=True,
        ).start()

    def _monitor_receipt(
        self,
        order_id: int,
        tx_hash: str,
        started: float,
        accounting: dict[str, Any],
    ) -> None:
        try:
            receipt = self._wait_for_receipt(tx_hash)
            if receipt is None:
                self.store.update_sniper_order(
                    order_id,
                    status="pending",
                    now=int(time.time()),
                    error="回执尚未出现；未重复广播不同交易",
                )
                return
            receipt_status = self._receipt_quantity(receipt.get("status"))
            if receipt_status not in {0, 1}:
                raise ValueError("receipt status is missing or invalid")
            success = receipt_status == 1
            amount_in_raw = max(0, int(accounting.get("amount_in_raw", 0) or 0))
            gas_reserved_wei = max(
                0,
                int(accounting.get("gas_reserved_wei", 0) or 0),
            )
            gas_used = self._receipt_quantity(receipt.get("gasUsed"))
            effective_gas_price = self._receipt_quantity(
                receipt.get("effectiveGasPrice")
            )
            actual_gas_cost_wei = (
                gas_used * effective_gas_price
                if gas_used is not None and effective_gas_price is not None
                else None
            )
            persist_noxa = False
            with self._receipt_settlement_lock:
                with self._state_lock:
                    if order_id in self._settled_receipt_orders:
                        return
                    same_session = bool(
                        int(accounting.get("session_generation", -1))
                        == self._session_generation
                        and str(accounting.get("profile_id", ""))
                        == self.profile.profile_id
                        and str(accounting.get("quote_token", "")).lower()
                        == self.quote_token.lower()
                    )
                    source = str(accounting.get("source", "")).lower()
                    token_key = str(accounting.get("token_address", "")).lower()
                    if source == "noxa":
                        same_session = bool(
                            same_session
                            and str(
                                accounting.get("factory_fingerprint", "")
                            ).lower()
                            == self._noxa_factory_fingerprint.lower()
                            and self._noxa_factory_fingerprint
                        )
                    quote_restored_raw = (
                        amount_in_raw if not success and same_session else 0
                    )
                    session_restored_raw = quote_restored_raw
                    native_adjustment_wei = 0
                    if same_session and actual_gas_cost_wei is not None:
                        native_adjustment_wei = (
                            gas_reserved_wei - actual_gas_cost_wei
                        )
                    settlement = {
                        "final": True,
                        "same_session": same_session,
                        "quote_restored_raw": str(quote_restored_raw),
                        "session_spent_restored_raw": str(session_restored_raw),
                        "gas_reserved_wei": str(gas_reserved_wei),
                        "actual_gas_cost_wei": (
                            str(actual_gas_cost_wei)
                            if actual_gas_cost_wei is not None
                            else ""
                        ),
                        "native_adjustment_wei": str(native_adjustment_wei),
                        "nonce_retained": True,
                        "session_token_retained": bool(
                            same_session and token_key in self._session_tokens
                        ),
                        "persistent_replay_tombstone": True,
                        "noxa_locked_token_retained": bool(
                            same_session
                            and source == "noxa"
                            and self._noxa_locked_token.lower() == token_key
                        ),
                        "settled_at_ms": int(time.time() * 1_000),
                    }
                    self.store.update_sniper_order(
                        order_id,
                        status="confirmed" if success else "reverted",
                        now=int(time.time()),
                        error="" if success else "链上执行回滚",
                        metadata={
                            "receipt": receipt,
                            "accounting_settlement": settlement,
                        },
                    )
                    if same_session and actual_gas_cost_wei is not None:
                        self._native_balance_wei = max(
                            0,
                            self._native_balance_wei + native_adjustment_wei,
                        )
                    if not success and same_session:
                        self._quote_balance_raw += amount_in_raw
                        self._session_spent_raw = max(
                            0,
                            self._session_spent_raw - amount_in_raw,
                        )
                        if source == "noxa":
                            for item in self._noxa_candidates:
                                if str(item.get("token_address", "")).lower() == token_key:
                                    item["classification"] = "reverted"
                                    item["execution_eligible"] = False
                                    item["blocked_reason"] = (
                                        "买入交易链上回滚；本 ARM 仍保持原 CA 首币锁"
                                    )
                                    item["reverted_at_ms"] = int(time.time() * 1_000)
                            persist_noxa = True
                    self._settled_receipt_orders.add(order_id)
                    if self._last_attempt.get("order_id") == order_id:
                        self._last_attempt["status"] = (
                            "confirmed" if success else "reverted"
                        )
                        self._last_attempt["receipt_at"] = int(time.time())
                        self._last_attempt["accounting_settlement"] = settlement
                        if not success:
                            self._last_attempt["error"] = "链上执行回滚"
                        self._stage(
                            self._latency_stages,
                            "confirmed" if success else "reverted",
                            started,
                        )
            if persist_noxa:
                self._persist_noxa_launch_watch()
        except (HttpRpcError, SniperError, TypeError, ValueError) as exc:
            self.store.update_sniper_order(
                order_id,
                status="pending",
                now=int(time.time()),
                error=f"回执监控失败: {exc}",
            )
        finally:
            self.store.close()

    def status(self) -> dict[str, Any]:
        try:
            wallet = self.wallet_pool.wallet(self.wallet_slot)
            configured_address = str(wallet.get("address", ""))
        except WalletPoolError:
            configured_address = ""
        with self._state_lock:
            ready = bool(
                self._armed
                and self._preheated
                and self._account is not None
                and self._nonce is not None
            )
            account_rows = []
            for item in self.profile.monitored_accounts:
                handle = str(item).lstrip("@")
                signal = self._account_signals.get(handle.lower(), {})
                account_rows.append(
                    {
                        "handle": handle,
                        "configured": bool(getattr(self.settings, "x_bearer_token", "")),
                        "connected": False,
                        "source": "x_stream",
                        "enabled": "x" in self.signal_sources,
                        **signal,
                    }
                )
            watcher_state = self.pool_watcher.state()
            noxa_watcher_state = self.noxa_watcher.state()
            noxa_api_state = self.noxa_api_watcher.state()
            noxa_event_at_ms = int(
                noxa_watcher_state.get("last_event_at_ms", 0)
                or int(noxa_watcher_state.get("last_event_at", 0) or 0) * 1_000
            )
            index_state = self.pool_index.state()
            pool_status = (
                "ready"
                if watcher_state["connected"]
                else "degraded"
                if watcher_state["last_error"]
                else "warming"
                if self._armed
                else "idle"
            )
            factory_status = (
                "disabled"
                if self.noxa_factory.lower()
                == NOXA_DISABLED_FACTORY_ADDRESS.lower()
                else "auto_verified"
                if self._noxa_factory_confirmed
                else "candidate"
            )
            candidate_rows = [dict(item) for item in reversed(self._noxa_candidates)]
            discovery_state = (
                "live"
                if self.profile.platform == "noxa"
                and noxa_event_at_ms > 0
                else "degraded"
                if self.profile.platform == "noxa"
                and noxa_watcher_state.get("last_error")
                else "coming_soon"
            )
            explorer = self.profile.explorer_url.rstrip("/")
            return {
                "armed": self._armed,
                "ready": ready,
                "preheated": self._preheated,
                "preheating": self._preheating,
                "live_mode": self._live_confirmed(),
                "live_confirmed": self._live_confirmed(),
                "dry_run_available": False,
                "error": self._error,
                "warning": self._warning,
                "profile": self.profile.public_dict(),
                "profile_catalog": self._profile_catalog_public(),
                "accounts": account_rows,
                "wallet": {
                    "slot": self.wallet_slot,
                    "address": self._wallet_address or configured_address,
                    "nonce": str(self._nonce) if self._nonce is not None else "",
                    "pending_nonce": str(self._nonce) if self._nonce is not None else "",
                    "reserved_nonce": str(self._nonce) if self._nonce is not None else "",
                    "native_balance_wei": str(self._native_balance_wei),
                    "quote_token": self.quote_token,
                    "quote_symbol": self.quote_symbol,
                    "quote_decimals": self.quote_decimals,
                    "quote_balance_raw": str(self._quote_balance_raw),
                    "usdg_balance_raw": str(self._quote_balance_raw),
                },
                "plan": {
                    "wallet_slot": self.wallet_slot,
                    "quote_token": self.quote_token,
                    "quote_symbol": self.quote_symbol,
                    "quote_decimals": self.quote_decimals,
                    "amount_in_raw": str(self._amount_in_raw),
                    "min_amount_out_raw": str(self._min_amount_out_raw),
                    "session_spend_limit_raw": str(self._session_spend_limit_raw),
                    "session_spent_raw": str(self._session_spent_raw),
                    "gas_limit": int(getattr(self.settings, "sniper_gas_limit", 800_000)),
                    "approval_gas_limit": int(
                        getattr(self.settings, "sniper_approval_gas_limit", 120_000)
                    ),
                    "rpc_min_interval_seconds": float(
                        getattr(self.settings, "sniper_rpc_min_interval_seconds", 0.10)
                    ),
                    "route_wait_seconds": float(
                        getattr(self.settings, "sniper_route_wait_seconds", 15)
                    ),
                    "v4_backfill_blocks": int(
                        getattr(self.settings, "sniper_v4_backfill_blocks", 5_000)
                    ),
                    "transaction_deadline_seconds": int(
                        getattr(
                            self.settings,
                            "sniper_transaction_deadline_seconds",
                            60,
                        )
                    ),
                    "profile_id": self.profile.profile_id,
                    "chain_id": self.profile.chain_id,
                    "route_order": list(self.profile.route_protocols),
                    "signal_sources": list(self.profile.signal_sources),
                    "quote": False,
                    "estimate_gas": False,
                    "broadcast": "official sequencer, dRPC only on failure",
                },
                "pool_index": {
                    **index_state,
                    **watcher_state,
                    "status": pool_status,
                    "pools_seen": index_state["routes"],
                    "factory_count": 2 if self.profile.platform == "noxa" else 1,
                    "router_count": 1,
                    "factories": (
                        [self.v3_factory, self.noxa_factory]
                        if self.profile.platform == "noxa"
                        else [self.v4_pool_manager]
                    ),
                    "routers": [self.router],
                    "last_block": getattr(self.pool_watcher, "last_block", 0),
                    "last_updated_at_ms": int(watcher_state["last_event_at"]) * 1_000,
                },
                "discovery": {
                    "platform_id": "noxa",
                    "state": discovery_state,
                    "last_checked_at_ms": int(
                        max(
                            noxa_event_at_ms,
                            int(noxa_api_state.get("last_polled_at_ms", 0) or 0),
                        )
                    ),
                    "sources": [
                        {
                            "id": "official_site",
                            "label": "NOXA 官网",
                            "state": "coming_soon",
                            "url": "https://noxa.fi/",
                            "error": "官网目前仍为 Coming Soon；不作为自动买入证据",
                        },
                        {
                            "id": "platform_api",
                            "label": "NOXA 官方 API",
                            "state": (
                                "online"
                                if noxa_api_state.get("connected")
                                else "error"
                                if noxa_api_state.get("last_error")
                                else "standby"
                            ),
                            "url": str(
                                getattr(
                                    self.settings,
                                    "sniper_noxa_api_url",
                                    "https://api.noxa.fi/api/tokens",
                                )
                            ),
                            "last_seen_at_ms": int(
                                noxa_api_state.get("last_success_at_ms", 0) or 0
                            ),
                            "latency_ms": float(
                                noxa_api_state.get("last_latency_ms", 0) or 0
                            ),
                            "error": str(
                                noxa_api_state.get("last_error", "")
                                or "API 仅补充元数据，不单独触发买入"
                            ),
                        },
                        {
                            "id": "factory_log",
                            "label": "TokenLaunched 日志",
                            "state": (
                                "online"
                                if noxa_watcher_state.get("connected")
                                else "error"
                                if noxa_watcher_state.get("last_error")
                                else "standby"
                            ),
                            "last_seen_at_ms": noxa_event_at_ms,
                            "error": str(
                                noxa_watcher_state.get("last_error", "") or ""
                            ),
                        },
                        {
                            "id": "deployer",
                            "label": "Factory 部署者",
                            "state": "observed",
                            "url": (
                                f"{explorer}/address/{self.noxa_factory_deployer}"
                                if explorer
                                else ""
                            ),
                            "error": "",
                        },
                    ],
                },
                "factory_watch": {
                    "address": self.noxa_factory,
                    "status": factory_status,
                    "deployer": self.noxa_factory_deployer,
                    "deployed_block": int(
                        self._noxa_factory_evidence.get("deployed_block", 0) or 0
                    ),
                    "verified_block": self._noxa_factory_verified_block,
                    "fingerprint": self._noxa_factory_fingerprint,
                    "runtime_code_hash": str(
                        self._noxa_factory_evidence.get("runtime_code_hash", "") or ""
                    ),
                    "creation_tx": str(
                        self._noxa_factory_evidence.get("creation_tx", "") or ""
                    ),
                    "verified_at_ms": int(
                        self._noxa_factory_evidence.get("verified_at_ms", 0) or 0
                    ),
                    "launch_enabled": None,
                    "factory_epoch": self._noxa_factory_epoch,
                    "launch_selector": "0xd9a4add3",
                    "token_launched_topic": NOXA_TOKEN_LAUNCHED_TOPIC,
                    "protocol": "v3",
                    "quote_symbol": "WETH",
                    "fee_bps": int(
                        getattr(self.settings, "sniper_noxa_v3_fee", 10_000)
                    )
                    // 100,
                    "router": self.router,
                    "pool_factory": self.v3_factory,
                    "position_manager": "0x73991a25C818Bf1f1128dEAaB1492D45638DE0D3",
                    "locker": "0x9A6931E371b62048C7543C7002C99D83685BD44d",
                    "last_event_block": int(
                        noxa_watcher_state.get("last_block", 0) or 0
                    ),
                    "last_event_at_ms": int(
                        noxa_event_at_ms
                    ),
                    "verification": {
                        "mode": (
                            "auto_verified"
                            if self._noxa_factory_confirmed
                            else "required"
                        ),
                        "auto_verified": self._noxa_factory_confirmed,
                        "evidence": (
                            [
                                "chain_id",
                                "runtime_code_hash",
                                "creation_transaction",
                                "deployer",
                                "creation_receipt",
                                "verified_block",
                            ]
                            if self._noxa_factory_confirmed
                            else []
                        ),
                        "required": [
                            "chain_id",
                            "runtime_code_hash",
                            "creation_transaction",
                            "deployer",
                            "creation_receipt",
                            "verified_block",
                        ],
                        "details": dict(self._noxa_factory_evidence),
                    },
                    "explorer_url": (
                        f"{explorer}/address/{self.noxa_factory}"
                        if explorer
                        else ""
                    ),
                    "error": str(noxa_watcher_state.get("last_error", "") or ""),
                },
                "launch_watch": {
                    "policy": "first_factory_event_plus_operator_or_official_x",
                    "test_tokens": "block",
                    "candidate_tokens": "watch_only",
                    "confirmed_tokens": "execute_once",
                    "locked_token": self._noxa_locked_token,
                    "candidates": candidate_rows,
                },
                "last_attempt": dict(self._last_attempt),
                "latency_stages": list(self._latency_stages),
                "queue_depth": self._queue.qsize(),
            }
