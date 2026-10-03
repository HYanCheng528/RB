from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import websocket
from eth_abi import decode
from eth_abi.exceptions import DecodingError
from eth_utils import to_checksum_address


NOXA_FACTORY_ADDRESS = "0xDd84fDdEA1206115B37dbBC0ba5721530E1bA9C5"
NOXA_DISABLED_FACTORY_ADDRESS = "0xD9eC2db5f3D1b236843925949fe5bd8a3836FCcB"
NOXA_FACTORY_DEPLOYER_ADDRESS = "0x63CD726Ccc6560F571861BbAb925f9AF4a6095B2"
NOXA_FACTORY_RUNTIME_CODE_HASH = (
    "0x81e342201a547e65aa21775597c4d9411bf7b38773f7d50ab0a30c1dc9f40fc7"
)
NOXA_FACTORY_CREATION_TX = (
    "0x1b7e0ad721a7b388b632b1cc8a91ee5189d767661597d99032a656a3f9a19ee3"
)
NOXA_FACTORY_CHAIN_ID = 4663
NOXA_API_URL = "https://api.noxa.fi/api/tokens"
NOXA_TOKEN_LAUNCHED_TOPIC = (
    "0xe0f2fe1352e2f75144ba7108a1ff91b507e2cd0c64767e325f6d42d5fdf29434"
)
NOXA_LAUNCH_TOKEN_SELECTOR = "d9a4add3"
NOXA_LAUNCH_TOKEN_INPUT_TYPES = (
    "(string,string,string,string,(string,string,string,string,string))",
    "uint256",
    "uint256",
    "bytes32",
)
NOXA_TOKEN_LAUNCHED_DATA_TYPES = ("address", "uint256", "bool", "uint256")
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"


class NoxaLaunchError(RuntimeError):
    pass


@dataclass(frozen=True)
class NoxaLaunchEvent:
    factory_address: str
    token_address: str
    deployer_address: str
    pool_address: str
    position_id: int
    initial_buy_amount: int
    flag: bool
    transaction_hash: str
    block_number: int
    log_index: int
    detected_at_ms: int

    def public_dict(self) -> dict[str, Any]:
        return asdict(self)


def _nonzero_address(value: Any, *, field: str) -> str:
    try:
        address = to_checksum_address(str(value or "").strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a valid EVM address") from exc
    if int(address, 16) == 0:
        raise ValueError(f"{field} cannot be the zero address")
    return address


def _indexed_address(value: Any, *, field: str) -> str:
    text = str(value or "").strip()
    if not text.startswith("0x") or len(text) != 66:
        raise ValueError(f"{field} must be a 32-byte indexed address topic")
    try:
        raw = bytes.fromhex(text[2:])
    except ValueError as exc:
        raise ValueError(f"{field} is not hexadecimal") from exc
    if raw[:12] != b"\x00" * 12:
        raise ValueError(f"{field} has non-zero address padding")
    return _nonzero_address("0x" + raw[-20:].hex(), field=field)


def _quantity(value: Any, *, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer quantity")
    try:
        if isinstance(value, int):
            result = value
        else:
            text = str(value or "").strip()
            if not text:
                raise ValueError
            result = int(text, 16) if text.lower().startswith("0x") else int(text, 10)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an integer quantity") from exc
    if result < 0:
        raise ValueError(f"{field} cannot be negative")
    return result


def _transaction_hash(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text.startswith("0x") or len(text) != 66:
        raise ValueError("transactionHash must be a 32-byte hash")
    try:
        bytes.fromhex(text[2:])
    except ValueError as exc:
        raise ValueError("transactionHash is not hexadecimal") from exc
    return text


def parse_noxa_launch_log(
    value: dict[str, Any],
    factory_address: str = NOXA_FACTORY_ADDRESS,
    *,
    detected_at_ms: int | None = None,
) -> NoxaLaunchEvent:
    """Strictly decode one NOXA ``TokenLaunched`` log.

    The supplied factory is an allow-list entry, not a trust promotion. Callers may
    listen to a candidate factory while keeping its confirmation state separately.
    """

    if not isinstance(value, dict):
        raise ValueError("NOXA launch log must be an object")
    if value.get("removed"):
        raise ValueError("removed NOXA launch logs are not actionable")

    expected_factory = _nonzero_address(factory_address, field="factory_address")
    emitter = _nonzero_address(value.get("address"), field="log emitter")
    if emitter.lower() != expected_factory.lower():
        raise ValueError("NOXA launch log came from an unexpected emitter")

    topics = value.get("topics")
    if not isinstance(topics, list) or len(topics) != 3:
        raise ValueError("NOXA TokenLaunched log must contain exactly three topics")
    if str(topics[0]).strip().lower() != NOXA_TOKEN_LAUNCHED_TOPIC:
        raise ValueError("log topic is not the NOXA TokenLaunched signature")
    token = _indexed_address(topics[1], field="token topic")
    deployer = _indexed_address(topics[2], field="deployer topic")

    data_text = str(value.get("data") or "").strip()
    if not data_text.startswith("0x") or len(data_text) != 2 + 32 * 4 * 2:
        raise ValueError("NOXA TokenLaunched data must contain exactly four ABI words")
    try:
        data = bytes.fromhex(data_text[2:])
        pool, position_id, flag, initial_buy_amount = decode(
            NOXA_TOKEN_LAUNCHED_DATA_TYPES,
            data,
            strict=True,
        )
    except (ValueError, DecodingError) as exc:
        raise ValueError("NOXA TokenLaunched data is malformed") from exc
    pool_address = _nonzero_address(pool, field="pool_address")

    detected = int(time.time() * 1_000) if detected_at_ms is None else int(detected_at_ms)
    if detected < 0:
        raise ValueError("detected_at_ms cannot be negative")
    return NoxaLaunchEvent(
        factory_address=expected_factory,
        token_address=token,
        deployer_address=deployer,
        pool_address=pool_address,
        position_id=int(position_id),
        initial_buy_amount=int(initial_buy_amount),
        flag=bool(flag),
        transaction_hash=_transaction_hash(value.get("transactionHash")),
        block_number=_quantity(value.get("blockNumber"), field="blockNumber"),
        log_index=_quantity(value.get("logIndex"), field="logIndex"),
        detected_at_ms=detected,
    )


def decode_noxa_launch_input(value: Any) -> dict[str, Any]:
    """Decode the current NOXA launchToken calldata.

    Invalid selectors and malformed ABI payloads raise ``ValueError`` so a caller
    cannot accidentally treat unrelated calldata as launch metadata.
    """

    text = str(value or "").strip()
    if not text.startswith("0x"):
        raise ValueError("NOXA launch calldata must start with 0x")
    raw_hex = text[2:]
    if len(raw_hex) < 8 or raw_hex[:8].lower() != NOXA_LAUNCH_TOKEN_SELECTOR:
        raise ValueError("transaction input is not the current NOXA launchToken call")
    if len(raw_hex) % 2 or len(raw_hex) > 262_144:
        raise ValueError("NOXA launch calldata has an invalid size")
    try:
        raw = bytes.fromhex(raw_hex[8:])
        values = decode(NOXA_LAUNCH_TOKEN_INPUT_TYPES, raw, strict=True)
    except (ValueError, DecodingError) as exc:
        raise ValueError("NOXA launchToken calldata is malformed") from exc

    params = values[0]
    if not isinstance(params, tuple) or len(params) != 5:
        raise ValueError("NOXA launchToken metadata tuple is malformed")
    socials_tuple = params[4]
    if not isinstance(socials_tuple, tuple) or len(socials_tuple) != 5:
        raise ValueError("NOXA launchToken socials tuple is malformed")
    name = str(params[0]).strip()
    symbol = str(params[1]).strip().lstrip("$")
    if not name or not symbol:
        raise ValueError("NOXA launchToken name and symbol cannot be empty")
    social_names = ("telegram", "twitter", "discord", "website", "farcaster")
    socials = {
        key: str(item).strip()
        for key, item in zip(social_names, socials_tuple)
        if str(item).strip()
    }
    salt = bytes(values[3])
    return {
        "name": name,
        "symbol": symbol,
        "image": str(params[2]).strip(),
        "description": str(params[3]).strip(),
        "socials": socials,
        "config_id": int(values[1]),
        "dex_id": int(values[2]),
        "salt": "0x" + salt.hex(),
    }


class NoxaLaunchWatcher:
    """Narrow WSS watcher for one candidate or explicitly confirmed NOXA factory."""

    def __init__(
        self,
        wss_url: str,
        timeout: int = 12,
        factory_address: str = NOXA_FACTORY_ADDRESS,
        on_event: Callable[[NoxaLaunchEvent], None] | None = None,
        *,
        connection_factory: Callable[..., Any] | None = None,
        backoff_initial_seconds: float = 0.5,
        backoff_max_seconds: float = 10.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.wss_url = str(wss_url or "").strip()
        if self.wss_url and not self.wss_url.lower().startswith(("ws://", "wss://")):
            raise ValueError("NOXA watcher URL must use ws:// or wss://")
        self.timeout = max(1, int(timeout))
        self.factory_address = _nonzero_address(
            factory_address,
            field="factory_address",
        )
        self.on_event = on_event or (lambda _event: None)
        self._connection_factory = connection_factory or websocket.create_connection
        self._backoff_initial = max(0.01, float(backoff_initial_seconds))
        self._backoff_max = max(self._backoff_initial, float(backoff_max_seconds))
        self._clock = clock
        self._factory_confirmed = False
        self._factory_generation = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._socket: Any | None = None
        self._socket_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self.connected = False
        self.last_event_at_ms = 0
        self.last_block = 0
        self.last_error = ""
        self.reconnects = 0
        self.connections = 0
        self.events_seen = 0
        self.events_delivered = 0
        self.decode_errors = 0
        self.callback_errors = 0
        self.removed_logs = 0
        self.backoff_seconds = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.wss_url and self.factory_address)

    @property
    def factory_confirmed(self) -> bool:
        with self._state_lock:
            return self._factory_confirmed

    def confirm_factory(self, factory_address: str | None = None) -> None:
        address = _nonzero_address(
            factory_address or self.factory_address,
            field="factory_address",
        )
        if address.lower() != self.factory_address.lower():
            raise ValueError("cannot confirm a factory that is not the current candidate")
        with self._state_lock:
            self._factory_confirmed = True

    def set_factory_candidate(self, factory_address: str) -> None:
        address = _nonzero_address(factory_address, field="factory_address")
        with self._state_lock:
            if address.lower() == self.factory_address.lower() and not self._factory_confirmed:
                return
            self.factory_address = address
            self._factory_confirmed = False
            self._factory_generation += 1
        self._close_socket()

    def start(self) -> None:
        if not self.configured:
            with self._state_lock:
                self.last_error = "NOXA WSS URL is not configured"
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="sniper-noxa-launch-logs",
            daemon=True,
        )
        self._thread.start()

    @staticmethod
    def _safe_close(connection: Any) -> None:
        try:
            connection.close()
        except (OSError, websocket.WebSocketException):
            pass

    def _close_socket(self) -> None:
        with self._socket_lock:
            connection = self._socket
            self._socket = None
        if connection is not None:
            self._safe_close(connection)

    def close(self) -> None:
        self._stop.set()
        self._close_socket()
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=max(5.0, float(self.timeout) + 2.0))
        if thread is None or not thread.is_alive():
            self._thread = None
        with self._state_lock:
            self.connected = False
            self.backoff_seconds = 0.0

    def _run_once(self) -> None:
        with self._state_lock:
            factory = self.factory_address
            generation = self._factory_generation
        connection = self._connection_factory(
            self.wss_url,
            timeout=self.timeout,
            enable_multithread=True,
        )
        connection.settimeout(1.0)
        with self._socket_lock:
            if self._stop.is_set():
                self._safe_close(connection)
                return
            self._socket = connection
        request_id = int(self._clock() * 1_000) & 0x7FFFFFFF
        request = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "eth_subscribe",
            "params": [
                "logs",
                {
                    "address": factory,
                    "topics": [NOXA_TOKEN_LAUNCHED_TOPIC],
                },
            ],
        }
        connection.send(json.dumps(request, separators=(",", ":")))
        subscription = ""
        try:
            while not self._stop.is_set():
                with self._state_lock:
                    if generation != self._factory_generation:
                        return
                try:
                    raw = connection.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if raw in {None, "", b""}:
                    raise NoxaLaunchError("NOXA WSS connection closed")
                try:
                    payload = json.loads(raw)
                except (TypeError, ValueError) as exc:
                    raise NoxaLaunchError("NOXA WSS returned malformed JSON") from exc
                if payload.get("id") == request_id:
                    if payload.get("error"):
                        error = payload["error"]
                        detail = (
                            error.get("message", str(error))
                            if isinstance(error, dict)
                            else str(error)
                        )
                        raise NoxaLaunchError(f"NOXA log subscription failed: {detail}")
                    subscription = str(payload.get("result") or "")
                    if not subscription:
                        raise NoxaLaunchError("NOXA WSS returned no subscription id")
                    with self._state_lock:
                        self.connected = True
                        self.connections += 1
                        self.last_error = ""
                        self.backoff_seconds = 0.0
                    continue
                params = payload.get("params")
                if not isinstance(params, dict) or not subscription:
                    continue
                if str(params.get("subscription") or "") != subscription:
                    continue
                result = params.get("result")
                if not isinstance(result, dict):
                    continue
                with self._state_lock:
                    self.events_seen += 1
                if result.get("removed"):
                    with self._state_lock:
                        self.removed_logs += 1
                    continue
                try:
                    event = parse_noxa_launch_log(
                        result,
                        factory,
                        detected_at_ms=int(self._clock() * 1_000),
                    )
                except (TypeError, ValueError):
                    with self._state_lock:
                        self.decode_errors += 1
                    continue
                with self._state_lock:
                    self.last_event_at_ms = event.detected_at_ms
                    self.last_block = max(self.last_block, event.block_number)
                try:
                    self.on_event(event)
                except Exception as exc:  # A consumer must not kill source monitoring.
                    with self._state_lock:
                        self.callback_errors += 1
                        self.last_error = f"NOXA event callback failed: {exc}"
                    continue
                with self._state_lock:
                    self.events_delivered += 1
        finally:
            with self._socket_lock:
                if self._socket is connection:
                    self._socket = None
            self._safe_close(connection)
            with self._state_lock:
                self.connected = False

    def _run(self) -> None:
        delay = self._backoff_initial
        while not self._stop.is_set():
            try:
                self._run_once()
                delay = self._backoff_initial
            except (
                OSError,
                TypeError,
                ValueError,
                NoxaLaunchError,
                websocket.WebSocketException,
            ) as exc:
                if self._stop.is_set():
                    break
                with self._state_lock:
                    self.last_error = str(exc)
                    self.reconnects += 1
                    self.backoff_seconds = delay
                if self._stop.wait(delay):
                    break
                delay = min(self._backoff_max, delay * 2.0)
        with self._state_lock:
            self.connected = False
            self.backoff_seconds = 0.0

    def state(self) -> dict[str, Any]:
        with self._state_lock:
            confirmed = self._factory_confirmed
            return {
                "configured": self.configured,
                "connected": self.connected,
                "thread_alive": bool(self._thread and self._thread.is_alive()),
                "transport": "wss_logs",
                "factory_address": self.factory_address,
                "factory_status": "confirmed" if confirmed else "candidate",
                "factory_candidate": not confirmed,
                "factory_confirmed": confirmed,
                "candidate_factories": [] if confirmed else [self.factory_address],
                "confirmed_factories": [self.factory_address] if confirmed else [],
                "topic": NOXA_TOKEN_LAUNCHED_TOPIC,
                "filter": {
                    "address": self.factory_address,
                    "topics": [NOXA_TOKEN_LAUNCHED_TOPIC],
                },
                "events_seen": self.events_seen,
                "events_delivered": self.events_delivered,
                "decode_errors": self.decode_errors,
                "callback_errors": self.callback_errors,
                "removed_logs": self.removed_logs,
                "connections": self.connections,
                "reconnects": self.reconnects,
                "backoff_seconds": self.backoff_seconds,
                "last_event_at_ms": self.last_event_at_ms,
                "last_block": self.last_block,
                "last_error": self.last_error,
            }


@dataclass(frozen=True)
class NoxaApiResponse:
    status: int
    payload: Any = None
    etag: str = ""
    retry_after: str = ""


def parse_noxa_api_items(value: Any) -> tuple[dict[str, Any], ...]:
    if isinstance(value, list):
        return tuple(dict(item) for item in value if isinstance(item, dict))
    if not isinstance(value, dict):
        return ()
    for key in ("tokens", "items", "results"):
        if key in value:
            return parse_noxa_api_items(value.get(key))
    if "data" in value:
        return parse_noxa_api_items(value.get("data"))
    return ()


class NoxaApiWatcher:
    """Low-rate official API watcher used only for metadata and candidates."""

    def __init__(
        self,
        on_items: Callable[[tuple[dict[str, Any], ...]], None],
        *,
        api_url: str = NOXA_API_URL,
        poll_seconds: float = 2.0,
        timeout: int = 8,
        max_backoff_seconds: float = 30.0,
        fetcher: Callable[[str, str, int], NoxaApiResponse] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.api_url = str(api_url or "").strip()
        self.poll_seconds = max(0.05, float(poll_seconds))
        self.timeout = max(1, int(timeout))
        self.max_backoff_seconds = max(
            self.poll_seconds,
            float(max_backoff_seconds),
        )
        self.on_items = on_items
        self._fetcher = fetcher or self._urllib_fetch
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._etag = ""
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self.connected = False
        self.last_status = 0
        self.last_error = ""
        self.last_latency_ms = 0.0
        self.last_polled_at_ms = 0
        self.last_success_at_ms = 0
        self.next_poll_seconds = self.poll_seconds
        self.consecutive_failures = 0
        self.requests = 0
        self.not_modified = 0
        self.items_seen = 0
        self.callback_errors = 0

    @property
    def configured(self) -> bool:
        return self.api_url.startswith(("http://", "https://"))

    @staticmethod
    def _urllib_fetch(url: str, etag: str, timeout: int) -> NoxaApiResponse:
        headers = {
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 HotspotRadar/1.0",
        }
        if etag:
            headers["If-None-Match"] = etag
        request = Request(url, headers=headers)
        try:
            with urlopen(request, timeout=timeout) as response:
                status = int(getattr(response, "status", response.getcode()))
                body = response.read()
                payload = json.loads(body) if body else None
                return NoxaApiResponse(
                    status=status,
                    payload=payload,
                    etag=str(response.headers.get("ETag") or ""),
                    retry_after=str(response.headers.get("Retry-After") or ""),
                )
        except HTTPError as exc:
            body = exc.read()
            try:
                payload = json.loads(body) if body else None
            except (TypeError, ValueError):
                payload = None
            return NoxaApiResponse(
                status=int(exc.code),
                payload=payload,
                etag=str(exc.headers.get("ETag") or "") if exc.headers else "",
                retry_after=(
                    str(exc.headers.get("Retry-After") or "") if exc.headers else ""
                ),
            )
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            raise NoxaLaunchError(f"NOXA API request failed: {exc}") from exc

    def _retry_after_seconds(self, value: str) -> float | None:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            return max(0.0, float(text))
        except ValueError:
            pass
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError, OverflowError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return max(0.0, parsed.timestamp() - self._wall_clock())

    def _failure_delay(self) -> float:
        exponent = max(0, self.consecutive_failures - 1)
        return min(self.max_backoff_seconds, self.poll_seconds * (2**exponent))

    def poll_once(self) -> float:
        if not self.configured:
            raise NoxaLaunchError("NOXA API URL is not configured")
        started = self._monotonic()
        with self._state_lock:
            etag = self._etag
        try:
            response = self._fetcher(self.api_url, etag, self.timeout)
            if not isinstance(response, NoxaApiResponse):
                raise TypeError("NOXA API fetcher must return NoxaApiResponse")
        except Exception as exc:
            latency = max(0.0, (self._monotonic() - started) * 1_000)
            with self._state_lock:
                self.requests += 1
                self.connected = False
                self.last_status = 0
                self.last_error = str(exc)
                self.last_latency_ms = latency
                self.last_polled_at_ms = int(self._wall_clock() * 1_000)
                self.consecutive_failures += 1
                self.next_poll_seconds = self._failure_delay()
                return self.next_poll_seconds

        latency = max(0.0, (self._monotonic() - started) * 1_000)
        now_ms = int(self._wall_clock() * 1_000)
        status = int(response.status)
        with self._state_lock:
            self.requests += 1
            self.last_status = status
            self.last_latency_ms = latency
            self.last_polled_at_ms = now_ms

        if status == 304:
            with self._state_lock:
                self.connected = True
                self.not_modified += 1
                self.last_success_at_ms = now_ms
                self.last_error = ""
                self.consecutive_failures = 0
                self.next_poll_seconds = self.poll_seconds
                if response.etag:
                    self._etag = response.etag
                return self.next_poll_seconds

        if status == 200:
            items = parse_noxa_api_items(response.payload)
            callback_error = ""
            try:
                self.on_items(items)
            except Exception as exc:  # Metadata consumers cannot stop polling.
                callback_error = str(exc)
            with self._state_lock:
                self.connected = True
                self.last_success_at_ms = now_ms
                self.last_error = (
                    f"NOXA API callback failed: {callback_error}" if callback_error else ""
                )
                self.callback_errors += int(bool(callback_error))
                self.consecutive_failures = 0
                self.items_seen += len(items)
                self.next_poll_seconds = self.poll_seconds
                if response.etag:
                    self._etag = response.etag
                return self.next_poll_seconds

        with self._state_lock:
            self.connected = False
            self.consecutive_failures += 1
            self.last_error = f"NOXA API HTTP {status}"
            if status == 429:
                retry_after = self._retry_after_seconds(response.retry_after)
                self.next_poll_seconds = (
                    self._failure_delay() if retry_after is None else retry_after
                )
            elif 500 <= status <= 599:
                self.next_poll_seconds = self._failure_delay()
            else:
                self.next_poll_seconds = self.poll_seconds
            return self.next_poll_seconds

    def _run(self) -> None:
        delay = 0.0
        while not self._stop.is_set():
            if delay and self._stop.wait(delay):
                break
            delay = self.poll_once()
        with self._state_lock:
            self.connected = False

    def start(self) -> None:
        if not self.configured:
            with self._state_lock:
                self.last_error = "NOXA API URL is not configured"
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="sniper-noxa-api",
            daemon=True,
        )
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        if thread is None or not thread.is_alive():
            self._thread = None
        with self._state_lock:
            self.connected = False

    def state(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "configured": self.configured,
                "connected": self.connected,
                "thread_alive": bool(self._thread and self._thread.is_alive()),
                "transport": "official_api_poll",
                "api_url": self.api_url,
                "mode": "metadata_candidate_only",
                "automatic_execution": False,
                "poll_seconds": self.poll_seconds,
                "next_poll_seconds": self.next_poll_seconds,
                "etag": self._etag,
                "requests": self.requests,
                "not_modified": self.not_modified,
                "items_seen": self.items_seen,
                "callback_errors": self.callback_errors,
                "consecutive_failures": self.consecutive_failures,
                "last_status": self.last_status,
                "last_latency_ms": round(self.last_latency_ms, 3),
                "last_polled_at_ms": self.last_polled_at_ms,
                "last_success_at_ms": self.last_success_at_ms,
                "last_error": self.last_error,
            }


__all__ = [
    "NOXA_API_URL",
    "NOXA_DISABLED_FACTORY_ADDRESS",
    "NOXA_FACTORY_ADDRESS",
    "NOXA_FACTORY_CHAIN_ID",
    "NOXA_FACTORY_CREATION_TX",
    "NOXA_FACTORY_DEPLOYER_ADDRESS",
    "NOXA_FACTORY_RUNTIME_CODE_HASH",
    "NOXA_LAUNCH_TOKEN_SELECTOR",
    "NOXA_TOKEN_LAUNCHED_TOPIC",
    "NoxaApiResponse",
    "NoxaApiWatcher",
    "NoxaLaunchError",
    "NoxaLaunchEvent",
    "NoxaLaunchWatcher",
    "decode_noxa_launch_input",
    "parse_noxa_api_items",
    "parse_noxa_launch_log",
]
