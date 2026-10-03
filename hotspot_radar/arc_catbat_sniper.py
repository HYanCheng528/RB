from __future__ import annotations

import argparse
import concurrent.futures
import http.client
import json
import logging
import os
import re
import signal
import ssl
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows development host
    fcntl = None  # type: ignore[assignment]

from eth_abi import encode
from eth_account import Account
from eth_utils import keccak, to_checksum_address

from .models import SocialPost
from .twitterapi_io import TwitterApiIoStream


CHAIN_ID = 5042
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
USDC_ADDRESS = "0x3600000000000000000000000000000000000000"
DEFAULT_FACTORY = "0xf0db7b58379503491d857db50ac9ece64c653918"
DEFAULT_ROUTER = "0x4c91c54e60b59b1f949af57064ea70bd73434720"
DEFAULT_QUOTER = "0x3d5dac9cc8b219cdc39abdc85e5cc0ae7f0cde1e"
USDC_CODE_HASH = (
    "0xc9987bd3af6b26a030951faa7eacc017b68343aeedf3ce5fe68f821c4b93939d"
)
FACTORY_CODE_HASH = (
    "0x621c4819f7b62d7ddb153206bc30950bcc3f5cc9d24c45661f8c2f31dcbd166d"
)
ROUTER_CODE_HASH = (
    "0x427a657b5f67ff274693102d9e20a641e391f7699569405c9ed6df13a6e71c93"
)
QUOTER_CODE_HASH = (
    "0xf222999269407743c526ee7c9d0c9b4fabec26773d48fd6fd257c5ebca976ea7"
)
OFFICIAL_X_USERNAME = "CatBatHatFatRat"
OFFICIAL_X_USER_ID = "2076251691788468224"
LIVE_CONFIRMATION = "LIVE_ARC_CATBAT_BUY_IS_IRREVERSIBLE"
NATIVE_WEI_PER_USDC_RAW = 10**12
ADDRESS_RE = re.compile(r"(?<![0-9A-Fa-f])0x[0-9A-Fa-f]{40}(?![0-9A-Fa-f])")
X_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
STOP_REQUESTED = threading.Event()


class SniperError(RuntimeError):
    pass


class RouteNotFound(SniperError):
    pass


class FundingPending(SniperError):
    pass


class BroadcastUncertain(SniperError):
    pass


class ProcessLock:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            os.close(self._fd)
            self._fd = -1
            raise SniperError(
                "another CatBat sniper process already owns this state"
            ) from error

    def close(self) -> None:
        if self._fd < 0:
            return
        if fcntl is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        os.close(self._fd)
        self._fd = -1


def _selector(signature: str) -> bytes:
    return keccak(text=signature)[:4]


def _hex_data(value: bytes) -> str:
    return "0x" + value.hex()


def _hex_int(value: Any) -> int:
    text = str(value or "0x0")
    return int(text, 16) if text.startswith("0x") else int(text)


def _runtime_code_hash(value: Any) -> str:
    raw = str(value or "0x")
    body = raw[2:] if raw.startswith("0x") else raw
    if not body:
        return ""
    return "0x" + keccak(bytes.fromhex(body)).hex()


def _bool_env(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().casefold() in {"1", "true", "yes", "on"}


def _int_env(name: str, default: int, *, minimum: int = 0) -> int:
    try:
        value = int(os.getenv(name, str(default)).strip())
    except ValueError as error:
        raise SniperError(f"{name} must be an integer") from error
    if value < minimum:
        raise SniperError(f"{name} must be >= {minimum}")
    return value


def _gwei_env(name: str, default: int, *, minimum: int = 0) -> int:
    return _int_env(name, default, minimum=minimum) * 1_000_000_000


def _https_urls(value: str) -> tuple[str, ...]:
    result: list[str] = []
    for item in value.split(","):
        url = item.strip()
        if not url:
            continue
        parsed = urllib.parse.urlsplit(url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise SniperError("RPC URLs must be credential-free HTTPS URLs")
        if url not in result:
            result.append(url)
    if not result:
        raise SniperError("at least one RPC URL is required")
    return tuple(result)


def _fee_tiers(value: str) -> tuple[int, ...]:
    result: list[int] = []
    for item in value.split(","):
        if not item.strip():
            continue
        fee = int(item.strip())
        if fee <= 0 or fee >= 1_000_000:
            raise SniperError("fee tiers must be between 1 and 999999")
        if fee not in result:
            result.append(fee)
    if not result:
        raise SniperError("at least one fee tier is required")
    return tuple(result)


def _usdc_raw(value: str) -> int:
    try:
        amount = Decimal(value)
    except InvalidOperation as error:
        raise SniperError("ARC_CATBAT_BUY_USDC is invalid") from error
    if amount < 0:
        raise SniperError("ARC_CATBAT_BUY_USDC cannot be negative")
    raw = amount * Decimal(1_000_000)
    if raw != raw.to_integral_value():
        raise SniperError("ARC_CATBAT_BUY_USDC supports at most 6 decimals")
    return int(raw)


@dataclass(frozen=True)
class Settings:
    content_url: str
    rpc_urls: tuple[str, ...]
    wallet_registry: Path
    wallet_slot: str
    state_file: Path
    factory: str
    router: str
    quoter: str
    fee_tiers: tuple[int, ...]
    buy_amount_raw: int
    min_out_raw: int
    slippage_bps: int
    use_quoter: bool
    poll_ms: int
    route_wait_ms: int
    account_refresh_ms: int
    http_timeout_ms: int
    gas_limit: int
    gas_multiplier_bps: int
    priority_fee_wei: int
    max_fee_floor_wei: int
    gas_retry_bump_bps: int
    gas_retry_wait_ms: int
    gas_retry_attempts: int
    receipt_poll_ms: int
    buy_on_startup_ca: bool
    x_enabled: bool
    x_username: str
    x_user_id: str
    twitterapi_io_api_key: str
    twitterapi_io_api_base: str
    twitterapi_io_wss_url: str
    x_backfill_seconds: int
    x_bridge_url: str
    x_bridge_poll_ms: int
    live: bool
    pushplus_url: str
    pushplus_token: str

    @classmethod
    def from_env(cls) -> "Settings":
        live_requested = _bool_env("ARC_CATBAT_LIVE")
        confirmation = os.getenv("ARC_CATBAT_LIVE_CONFIRMATION", "").strip()
        if live_requested and confirmation != LIVE_CONFIRMATION:
            raise SniperError(
                "live mode requires ARC_CATBAT_LIVE_CONFIRMATION="
                + LIVE_CONFIRMATION
            )
        registry = os.getenv(
            "HOTSPOT_WALLET_REGISTRY",
            "/var/lib/robinhood-launcher/wallets/registry.json",
        ).strip()
        settings = cls(
            content_url=os.getenv(
                "ARC_CATBAT_CONTENT_URL",
                "https://catbathatfatrat.com/api/content",
            ).strip(),
            rpc_urls=_https_urls(
                os.getenv(
                    "ARC_CATBAT_RPC_URLS",
                    "https://rpc.blockdaemon.mainnet.arc.io,"
                    "https://5042.rpc.thirdweb.com",
                )
            ),
            wallet_registry=Path(registry),
            wallet_slot=os.getenv("ARC_CATBAT_WALLET_SLOT", "wallet-01").strip(),
            state_file=Path(
                os.getenv(
                    "ARC_CATBAT_STATE_FILE",
                    "/var/lib/catbat-arc-sniper/state.json",
                )
            ),
            factory=to_checksum_address(
                os.getenv("ARC_CATBAT_V3_FACTORY", DEFAULT_FACTORY).strip()
            ),
            router=to_checksum_address(
                os.getenv("ARC_CATBAT_V3_ROUTER", DEFAULT_ROUTER).strip()
            ),
            quoter=to_checksum_address(
                os.getenv("ARC_CATBAT_V3_QUOTER", DEFAULT_QUOTER).strip()
            ),
            fee_tiers=_fee_tiers(
                os.getenv("ARC_CATBAT_V3_FEE_TIERS", "10000,3000,500,100")
            ),
            buy_amount_raw=_usdc_raw(
                os.getenv("ARC_CATBAT_BUY_USDC", "0").strip()
            ),
            min_out_raw=_int_env("ARC_CATBAT_MIN_OUT_RAW", 1, minimum=0),
            slippage_bps=_int_env(
                "ARC_CATBAT_SLIPPAGE_BPS", 3_000, minimum=1
            ),
            use_quoter=_bool_env("ARC_CATBAT_USE_QUOTER", False),
            poll_ms=_int_env("ARC_CATBAT_POLL_MS", 250, minimum=100),
            route_wait_ms=_int_env(
                "ARC_CATBAT_ROUTE_WAIT_MS", 15_000, minimum=0
            ),
            account_refresh_ms=_int_env(
                "ARC_CATBAT_ACCOUNT_REFRESH_MS", 1_000, minimum=250
            ),
            http_timeout_ms=_int_env(
                "ARC_CATBAT_HTTP_TIMEOUT_MS", 2_000, minimum=500
            ),
            gas_limit=_int_env(
                "ARC_CATBAT_GAS_LIMIT", 500_000, minimum=100_000
            ),
            gas_multiplier_bps=_int_env(
                "ARC_CATBAT_GAS_MULTIPLIER_BPS", 25_000, minimum=10_000
            ),
            priority_fee_wei=_gwei_env(
                "ARC_CATBAT_PRIORITY_FEE_GWEI", 60, minimum=1
            ),
            max_fee_floor_wei=_gwei_env(
                "ARC_CATBAT_MAX_FEE_GWEI", 100, minimum=1
            ),
            gas_retry_bump_bps=_int_env(
                "ARC_CATBAT_GAS_RETRY_BUMP_BPS", 12_500, minimum=11_000
            ),
            gas_retry_wait_ms=_int_env(
                "ARC_CATBAT_GAS_RETRY_WAIT_MS", 1_250, minimum=200
            ),
            gas_retry_attempts=_int_env(
                "ARC_CATBAT_GAS_RETRY_ATTEMPTS", 3, minimum=1
            ),
            receipt_poll_ms=_int_env(
                "ARC_CATBAT_RECEIPT_POLL_MS", 200, minimum=100
            ),
            buy_on_startup_ca=_bool_env(
                "ARC_CATBAT_BUY_ON_STARTUP_CA", False
            ),
            x_enabled=_bool_env("ARC_CATBAT_X_ENABLED", True),
            x_username=os.getenv(
                "ARC_CATBAT_X_USERNAME", OFFICIAL_X_USERNAME
            ).strip().lstrip("@"),
            x_user_id=os.getenv(
                "ARC_CATBAT_X_USER_ID", OFFICIAL_X_USER_ID
            ).strip(),
            twitterapi_io_api_key=os.getenv(
                "TWITTERAPI_IO_KEY", ""
            ).strip(),
            twitterapi_io_api_base=os.getenv(
                "TWITTERAPI_IO_API_BASE", "https://api.twitterapi.io"
            ).strip().rstrip("/"),
            twitterapi_io_wss_url=os.getenv(
                "TWITTERAPI_IO_WSS_URL",
                "wss://ws.twitterapi.io/twitter/tweet/websocket",
            ).strip(),
            x_backfill_seconds=_int_env(
                "ARC_CATBAT_X_BACKFILL_SECONDS", 120, minimum=0
            ),
            x_bridge_url=os.getenv(
                "ARC_CATBAT_X_BRIDGE_URL",
                "http://127.0.0.1:8789/api/posts?limit=100",
            ).strip(),
            x_bridge_poll_ms=_int_env(
                "ARC_CATBAT_X_BRIDGE_POLL_MS", 100, minimum=50
            ),
            live=live_requested,
            pushplus_url=os.getenv(
                "PUSHPLUS_URL", "https://www.pushplus.plus/send"
            ).strip(),
            pushplus_token=os.getenv("PUSHPLUS_TOKEN", "").strip(),
        )
        parsed_content = urllib.parse.urlsplit(settings.content_url)
        if parsed_content.scheme != "https" or not parsed_content.hostname:
            raise SniperError("ARC_CATBAT_CONTENT_URL must use HTTPS")
        if not settings.wallet_slot:
            raise SniperError("ARC_CATBAT_WALLET_SLOT is required")
        if settings.live and settings.buy_amount_raw <= 0:
            raise SniperError("live mode requires ARC_CATBAT_BUY_USDC > 0")
        if settings.slippage_bps >= 10_000:
            raise SniperError("ARC_CATBAT_SLIPPAGE_BPS must be < 10000")
        if settings.gas_retry_attempts > 5:
            raise SniperError("ARC_CATBAT_GAS_RETRY_ATTEMPTS must be <= 5")
        if not X_USERNAME_RE.fullmatch(settings.x_username):
            raise SniperError("ARC_CATBAT_X_USERNAME is invalid")
        if not settings.x_user_id.isdigit():
            raise SniperError("ARC_CATBAT_X_USER_ID is invalid")
        parsed_twitter_api = urllib.parse.urlsplit(
            settings.twitterapi_io_api_base
        )
        parsed_twitter_wss = urllib.parse.urlsplit(
            settings.twitterapi_io_wss_url
        )
        if settings.x_enabled and settings.twitterapi_io_api_key:
            if (
                parsed_twitter_api.scheme != "https"
                or not parsed_twitter_api.hostname
            ):
                raise SniperError("TWITTERAPI_IO_API_BASE must use HTTPS")
            if (
                parsed_twitter_wss.scheme != "wss"
                or not parsed_twitter_wss.hostname
            ):
                raise SniperError("TWITTERAPI_IO_WSS_URL must use WSS")
        if settings.live:
            if settings.x_username.casefold() != (
                OFFICIAL_X_USERNAME.casefold()
            ):
                raise SniperError(
                    "live mode requires the pinned official X username"
                )
            if settings.x_user_id != OFFICIAL_X_USER_ID:
                raise SniperError(
                    "live mode requires the pinned official X user id"
                )
            if settings.factory.lower() != DEFAULT_FACTORY.lower():
                raise SniperError("live mode requires the pinned V3 factory")
            if settings.router.lower() != DEFAULT_ROUTER.lower():
                raise SniperError("live mode requires the pinned V3 router")
            if settings.quoter.lower() != DEFAULT_QUOTER.lower():
                raise SniperError("live mode requires the pinned V3 quoter")
            expected_binding = (
                f"{settings.wallet_slot}:{settings.buy_amount_raw}:"
                f"{settings.router.lower()}:{settings.quoter.lower()}:"
                f"{int(settings.use_quoter)}:{settings.slippage_bps}:"
                f"{settings.min_out_raw}"
            )
            supplied_binding = os.getenv(
                "ARC_CATBAT_LIVE_BINDING", ""
            ).strip()
            if supplied_binding != expected_binding:
                raise SniperError(
                    "live mode requires ARC_CATBAT_LIVE_BINDING="
                    + expected_binding
                )
        return settings


class JsonRpcClient:
    def __init__(self, url: str, timeout_seconds: float) -> None:
        parsed = urllib.parse.urlsplit(url)
        self.url = url
        self.host = str(parsed.hostname)
        self.port = parsed.port or 443
        self.path = parsed.path or "/"
        if parsed.query:
            self.path += "?" + parsed.query
        self.timeout_seconds = timeout_seconds
        self._connection: http.client.HTTPSConnection | None = None
        self._lock = threading.Lock()
        self._next_id = 0

    def _connect(self) -> http.client.HTTPSConnection:
        if self._connection is None:
            self._connection = http.client.HTTPSConnection(
                self.host,
                self.port,
                timeout=self.timeout_seconds,
                context=ssl.create_default_context(),
            )
        return self._connection

    def _request(self, payload: Any) -> Any:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        with self._lock:
            for attempt in range(2):
                try:
                    connection = self._connect()
                    connection.request(
                        "POST",
                        self.path,
                        body=body,
                        headers={
                            "Content-Type": "application/json",
                            "Accept": "application/json",
                            "Connection": "keep-alive",
                            "User-Agent": "CatBatArcSniper/0.1",
                        },
                    )
                    response = connection.getresponse()
                    raw = response.read()
                    if response.status != 200:
                        raise SniperError(
                            f"RPC {self.host} returned HTTP {response.status}"
                        )
                    return json.loads(raw)
                except (
                    OSError,
                    TimeoutError,
                    http.client.HTTPException,
                    json.JSONDecodeError,
                ):
                    self.close()
                    if attempt:
                        raise
        raise SniperError("unreachable RPC request state")

    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    def call(self, method: str, params: list[Any]) -> Any:
        request_id = self._id()
        reply = self._request(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params,
            }
        )
        if not isinstance(reply, dict):
            raise SniperError(f"RPC {self.host} returned a non-object")
        if reply.get("error"):
            raise SniperError(
                f"RPC {self.host} {method} error: "
                f"{json.dumps(reply['error'], ensure_ascii=False)}"
            )
        return reply.get("result")

    def batch(self, calls: Iterable[tuple[str, list[Any]]]) -> list[Any]:
        payload: list[dict[str, Any]] = []
        order: list[int] = []
        for method, params in calls:
            request_id = self._id()
            order.append(request_id)
            payload.append(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params,
                }
            )
        raw_reply = self._request(payload)
        if not isinstance(raw_reply, list):
            raise SniperError(f"RPC {self.host} returned a non-list batch")
        replies = {
            int(item.get("id")): item
            for item in raw_reply
            if isinstance(item, dict) and item.get("id") is not None
        }
        result: list[Any] = []
        for request_id in order:
            item = replies.get(request_id)
            if item is None:
                raise SniperError(f"RPC {self.host} omitted a batch result")
            if item.get("error"):
                raise SniperError(
                    f"RPC {self.host} batch error: "
                    f"{json.dumps(item['error'], ensure_ascii=False)}"
                )
            result.append(item.get("result"))
        return result

    def batch_tolerant(
        self, calls: Iterable[tuple[str, list[Any]]]
    ) -> list[Any | None]:
        payload: list[dict[str, Any]] = []
        order: list[int] = []
        for method, params in calls:
            request_id = self._id()
            order.append(request_id)
            payload.append(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params,
                }
            )
        raw_reply = self._request(payload)
        if not isinstance(raw_reply, list):
            raise SniperError(f"RPC {self.host} returned a non-list batch")
        replies = {
            int(item.get("id")): item
            for item in raw_reply
            if isinstance(item, dict) and item.get("id") is not None
        }
        result: list[Any | None] = []
        for request_id in order:
            item = replies.get(request_id)
            if item is None or item.get("error"):
                result.append(None)
            else:
                result.append(item.get("result"))
        return result

    def close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass


class RpcPool:
    def __init__(self, urls: tuple[str, ...], timeout_seconds: float) -> None:
        self.clients = tuple(JsonRpcClient(url, timeout_seconds) for url in urls)
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=max(4, len(self.clients) * 2),
            thread_name_prefix="arc-rpc",
        )

    def verify(self) -> dict[str, int]:
        result: dict[str, int] = {}
        errors: list[str] = []
        healthy: list[JsonRpcClient] = []
        for client in self.clients:
            try:
                chain_id = _hex_int(client.call("eth_chainId", []))
                if chain_id != CHAIN_ID:
                    raise SniperError(
                        f"chain {chain_id}, expected {CHAIN_ID}"
                    )
                healthy.append(client)
            except Exception as error:
                errors.append(f"{client.host}: {error}")
                continue
            try:
                result[client.host] = _hex_int(
                    client.call("eth_blockNumber", [])
                )
            except Exception as error:
                errors.append(
                    f"{client.host}: block-number preheat failed: {error}"
                )
        if not healthy:
            raise SniperError("all configured RPCs failed: " + "; ".join(errors))
        self.clients = tuple(healthy)
        for error in errors:
            logging.warning("RPC preheat degraded: %s", error)
        return result

    def first_batch(
        self, calls: list[tuple[str, list[Any]]]
    ) -> tuple[JsonRpcClient, list[Any]]:
        futures = {
            self._executor.submit(client.batch, calls): client
            for client in self.clients
        }
        errors: list[str] = []
        for future in concurrent.futures.as_completed(futures):
            client = futures[future]
            try:
                return client, future.result()
            except Exception as error:
                errors.append(f"{client.host}: {error}")
        raise SniperError("all RPCs failed: " + "; ".join(errors))

    def broadcast(self, raw_transaction: bytes, expected_hash: str) -> str:
        raw_hex = _hex_data(raw_transaction)
        futures = {
            self._executor.submit(
                client.call, "eth_sendRawTransaction", [raw_hex]
            ): client
            for client in self.clients
        }
        errors: list[str] = []
        accepted = False
        for future in concurrent.futures.as_completed(futures):
            client = futures[future]
            try:
                returned = str(future.result())
                if returned.lower() != expected_hash.lower():
                    errors.append(f"{client.host}: returned another hash")
                    continue
                accepted = True
            except Exception as error:
                text = str(error)
                if "already known" in text.casefold():
                    accepted = True
                else:
                    errors.append(f"{client.host}: {text}")
        if not accepted:
            raise SniperError("broadcast rejected: " + "; ".join(errors))
        return expected_hash

    def first_receipt(
        self, transaction_hashes: Iterable[str]
    ) -> dict[str, Any] | None:
        hashes = tuple(
            dict.fromkeys(
                str(value)
                for value in transaction_hashes
                if str(value).startswith("0x")
            )
        )
        if not hashes:
            return None
        calls = [
            ("eth_getTransactionReceipt", [transaction_hash])
            for transaction_hash in hashes
        ]
        futures = {
            self._executor.submit(client.batch_tolerant, calls): client
            for client in self.clients
        }
        for future in concurrent.futures.as_completed(futures):
            try:
                values = future.result()
            except Exception:
                continue
            for value in values:
                if isinstance(value, dict) and value.get("transactionHash"):
                    return value
        return None

    def latest_nonce(self, address: str) -> int:
        futures = {
            self._executor.submit(
                client.call,
                "eth_getTransactionCount",
                [address, "latest"],
            ): client
            for client in self.clients
        }
        errors: list[str] = []
        for future in concurrent.futures.as_completed(futures):
            client = futures[future]
            try:
                return _hex_int(future.result())
            except Exception as error:
                errors.append(f"{client.host}: {error}")
        raise SniperError("all RPC nonce checks failed: " + "; ".join(errors))

    def close(self) -> None:
        for client in self.clients:
            client.close()
        self._executor.shutdown(wait=False, cancel_futures=True)


class ContentWatcher:
    def __init__(self, url: str, timeout_seconds: float) -> None:
        parsed = urllib.parse.urlsplit(url)
        self.host = str(parsed.hostname)
        self.port = parsed.port or 443
        self.path = parsed.path or "/"
        if parsed.query:
            self.path += "?" + parsed.query
        self.timeout_seconds = timeout_seconds
        self._connection: http.client.HTTPSConnection | None = None

    def _connect(self) -> http.client.HTTPSConnection:
        if self._connection is None:
            self._connection = http.client.HTTPSConnection(
                self.host,
                self.port,
                timeout=self.timeout_seconds,
                context=ssl.create_default_context(),
            )
        return self._connection

    def fetch(self) -> tuple[str, str]:
        for attempt in range(2):
            try:
                connection = self._connect()
                connection.request(
                    "GET",
                    self.path,
                    headers={
                        "Accept": "application/json",
                        "Cache-Control": "no-cache",
                        "Pragma": "no-cache",
                        "Connection": "keep-alive",
                        "User-Agent": "CatBatArcSniper/0.1",
                    },
                )
                response = connection.getresponse()
                raw = response.read(512 * 1024)
                if response.status != 200:
                    raise SniperError(
                        f"content API returned HTTP {response.status}"
                    )
                payload = json.loads(raw)
                html_fields = payload.get("html")
                config = payload.get("config")
                if not isinstance(html_fields, dict) or not isinstance(
                    config, dict
                ):
                    raise SniperError("content API schema changed")
                ca_text = str(html_fields.get("ca-text", "") or "")
                matches = ADDRESS_RE.findall(ca_text)
                address = (
                    to_checksum_address(matches[0])
                    if len({item.casefold() for item in matches}) == 1
                    else ""
                )
                return address, ca_text
            except (
                OSError,
                TimeoutError,
                http.client.HTTPException,
                json.JSONDecodeError,
            ):
                self.close()
                if attempt:
                    raise
        raise SniperError("unreachable content request state")

    def close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass


class LauncherPostsWatcher:
    def __init__(self, url: str, timeout_seconds: float) -> None:
        parsed = urllib.parse.urlsplit(url)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username
            or parsed.password
        ):
            raise SniperError(
                "ARC_CATBAT_X_BRIDGE_URL must be loopback HTTP"
            )
        self.url = url
        self.timeout_seconds = timeout_seconds

    def fetch(self) -> list[SocialPost]:
        request = urllib.request.Request(
            self.url,
            headers={
                "Accept": "application/json",
                "Cache-Control": "no-cache",
                "User-Agent": "CatBatArcSniper/0.1",
            },
        )
        with urllib.request.urlopen(
            request, timeout=self.timeout_seconds
        ) as response:
            raw = response.read(2 * 1024 * 1024)
        payload = json.loads(raw)
        rows = payload.get("posts") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise SniperError("local X bridge returned an invalid payload")
        result: list[SocialPost] = []
        for item in rows:
            if not isinstance(item, dict) or not item.get("post_id"):
                continue
            result.append(
                SocialPost(
                    post_id=str(item["post_id"]),
                    author=str(item.get("author", "")),
                    author_id=str(item.get("author_id", "")),
                    text=str(item.get("text", "")),
                    created_at=int(item.get("created_at", 0) or 0),
                    fetched_at=int(item.get("fetched_at", 0) or 0),
                    url=str(item.get("url", "")),
                    is_reply=bool(item.get("is_reply", False)),
                    is_repost=bool(item.get("is_repost", False)),
                    event_type=str(item.get("event_type", "post")),
                )
            )
        return result


def encode_get_pool(token: str, fee: int, factory: str) -> tuple[str, list[Any]]:
    data = _selector("getPool(address,address,uint24)") + encode(
        ["address", "address", "uint24"],
        [USDC_ADDRESS, token, int(fee)],
    )
    return "eth_call", [{"to": factory, "data": _hex_data(data)}, "latest"]


def encode_quote_exact_input_single(
    *, token: str, fee: int, amount_in: int, quoter: str
) -> tuple[str, list[Any]]:
    params_type = "(address,address,uint256,uint24,uint160)"
    data = _selector(f"quoteExactInputSingle({params_type})") + encode(
        [params_type],
        [(USDC_ADDRESS, token, int(amount_in), int(fee), 0)],
    )
    return "eth_call", [{"to": quoter, "data": _hex_data(data)}, "latest"]


def decode_uint256_word(value: Any, word: int = 0) -> int:
    raw = str(value or "0x")
    body = raw[2:] if raw.startswith("0x") else raw
    start = int(word) * 64
    if len(body) < start + 64:
        raise SniperError("RPC result is shorter than one ABI word")
    return int(body[start : start + 64], 16)


def decode_address(value: Any) -> str:
    raw = str(value or "0x")
    body = raw[2:] if raw.startswith("0x") else raw
    if len(body) < 64:
        return ZERO_ADDRESS
    return to_checksum_address("0x" + body[-40:])


def encode_balance_of(owner: str) -> str:
    return _hex_data(
        _selector("balanceOf(address)") + encode(["address"], [owner])
    )


def encode_allowance(owner: str, spender: str) -> str:
    return _hex_data(
        _selector("allowance(address,address)")
        + encode(["address", "address"], [owner, spender])
    )


def encode_approve(spender: str, amount: int) -> str:
    return _hex_data(
        _selector("approve(address,uint256)")
        + encode(["address", "uint256"], [spender, int(amount)])
    )


def encode_exact_input_single(
    *,
    token_out: str,
    fee: int,
    recipient: str,
    amount_in: int,
    min_amount_out: int,
) -> str:
    params_type = "(address,address,uint24,address,uint256,uint256,uint160)"
    params = (
        USDC_ADDRESS,
        token_out,
        int(fee),
        recipient,
        int(amount_in),
        int(min_amount_out),
        0,
    )
    return _hex_data(
        _selector(f"exactInputSingle({params_type})")
        + encode([params_type], [params])
    )


def load_wallet(
    registry_path: Path, slot: str, *, decrypt: bool
) -> tuple[str, Any | None]:
    payload = json.loads(registry_path.read_text(encoding="utf-8"))
    wallets = payload.get("wallets")
    if not isinstance(wallets, list):
        raise SniperError("wallet registry is invalid")
    wallet = next(
        (
            item
            for item in wallets
            if isinstance(item, dict) and str(item.get("slot")) == slot
        ),
        None,
    )
    if wallet is None:
        raise SniperError(f"wallet slot not found: {slot}")
    if not bool(wallet.get("enabled", True)):
        raise SniperError(f"wallet slot is disabled: {slot}")
    expected = to_checksum_address(str(wallet.get("address", "")).strip())
    if not decrypt:
        return expected, None

    password = os.getenv("LAUNCH_KEYSTORE_PASSWORD", "").strip()
    if not password:
        raise SniperError("LAUNCH_KEYSTORE_PASSWORD is missing")
    keyfile_name = str(wallet.get("keyfile", ""))
    if not keyfile_name or Path(keyfile_name).name != keyfile_name:
        raise SniperError("wallet keyfile name is invalid")
    keyfile = json.loads(
        (registry_path.parent / keyfile_name).read_text(encoding="utf-8")
    )
    private_key = Account.decrypt(keyfile, password)
    try:
        account = Account.from_key(private_key)
    finally:
        del private_key
    if account.address.lower() != expected.lower():
        raise SniperError("wallet registry address does not match keyfile")
    return expected, account


class State:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, Any] = {}
        if path.is_file():
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(value, dict):
                    self.data = value
            except (OSError, json.JSONDecodeError):
                logging.warning("state file is invalid; starting with empty state")
        self._lock = threading.Lock()

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(
                f".{self.path.name}.{os.getpid()}."
                f"{threading.get_ident()}.{time.time_ns()}.tmp"
            )
            payload = (
                json.dumps(self.data, ensure_ascii=False, indent=2) + "\n"
            )
            descriptor = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
            try:
                with os.fdopen(
                    descriptor, "w", encoding="utf-8"
                ) as handle:
                    descriptor = -1
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
                os.chmod(self.path, 0o600)
                if os.name != "nt":
                    directory = os.open(self.path.parent, os.O_RDONLY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
            finally:
                if descriptor >= 0:
                    os.close(descriptor)
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass


class ArcCatBatSniper:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._process_lock = ProcessLock(
            settings.state_file.with_suffix(
                settings.state_file.suffix + ".lock"
            )
        )
        self.rpc = RpcPool(
            settings.rpc_urls, settings.http_timeout_ms / 1_000
        )
        self.watcher = ContentWatcher(
            settings.content_url, settings.http_timeout_ms / 1_000
        )
        x_rule_tag = (
            "catbat-sniper:official:" + settings.x_user_id
        )
        self.x_stream = TwitterApiIoStream(
            settings.twitterapi_io_api_key,
            settings.twitterapi_io_api_base,
            settings.twitterapi_io_wss_url,
            ((f"from:{settings.x_username}", x_rule_tag),),
            timeout=max(5, settings.http_timeout_ms // 1_000),
            rule_interval_seconds=1.0,
            backfill_seconds=settings.x_backfill_seconds,
            account_channels={
                settings.x_username.casefold(): "priority_account"
            },
            managed_rule_prefix="catbat-sniper:",
        )
        self.x_bridge = LauncherPostsWatcher(
            settings.x_bridge_url,
            max(0.5, settings.http_timeout_ms / 1_000),
        )
        self.state = State(settings.state_file)
        self._wallet_address, self.account = load_wallet(
            settings.wallet_registry,
            settings.wallet_slot,
            decrypt=settings.live,
        )
        self._hot_lock = threading.Lock()
        self._nonce = 0
        self._gas_price = 0
        self._balance_raw = 0
        self._allowance_raw = 0
        self._last_refresh = 0.0
        self._refresh_thread: threading.Thread | None = None
        self._x_bridge_thread: threading.Thread | None = None
        self._trigger_lock = threading.RLock()
        self._retry_lock = threading.Lock()
        self._retry_tokens: set[str] = set()

    @property
    def wallet_address(self) -> str:
        return self._wallet_address

    def refresh_hot_state(self) -> None:
        calls = [
            (
                "eth_getTransactionCount",
                [self.wallet_address, "pending"],
            ),
            ("eth_gasPrice", []),
            (
                "eth_call",
                [
                    {
                        "to": USDC_ADDRESS,
                        "data": encode_balance_of(self.wallet_address),
                    },
                    "latest",
                ],
            ),
            (
                "eth_call",
                [
                    {
                        "to": USDC_ADDRESS,
                        "data": encode_allowance(
                            self.wallet_address, self.settings.router
                        ),
                    },
                    "latest",
                ],
            ),
        ]
        _client, values = self.rpc.first_batch(calls)
        with self._hot_lock:
            self._nonce = max(self._nonce, _hex_int(values[0]))
            self._gas_price = _hex_int(values[1])
            self._balance_raw = _hex_int(values[2])
            self._allowance_raw = _hex_int(values[3])
            self._last_refresh = time.monotonic()

    def hot_state(self) -> dict[str, int]:
        with self._hot_lock:
            return {
                "nonce": self._nonce,
                "gas_price": self._gas_price,
                "balance_raw": self._balance_raw,
                "allowance_raw": self._allowance_raw,
                "age_ms": int(
                    max(0.0, time.monotonic() - self._last_refresh) * 1_000
                ),
            }

    def reserve_nonce(self, nonce: int) -> None:
        with self._hot_lock:
            self._nonce = max(self._nonce, int(nonce) + 1)

    def required_balance_raw(self, hot: dict[str, int]) -> int:
        maximum_fee = self._fee_fields(hot["gas_price"])[
            "maxFeePerGas"
        ]
        maximum_gas_native = self.settings.gas_limit * maximum_fee
        gas_headroom_raw = (
            maximum_gas_native + NATIVE_WEI_PER_USDC_RAW - 1
        ) // NATIVE_WEI_PER_USDC_RAW
        return self.settings.buy_amount_raw + gas_headroom_raw

    def _refresh_loop(self) -> None:
        interval = self.settings.account_refresh_ms / 1_000
        while not STOP_REQUESTED.wait(interval):
            try:
                self.refresh_hot_state()
                hot = self.hot_state()
                if (
                    self.settings.live
                    and hot["allowance_raw"]
                    < self.settings.buy_amount_raw
                    and hot["balance_raw"] >= self.required_balance_raw(hot)
                ):
                    self.prepare_allowance()
            except FundingPending as error:
                logging.warning("allowance repair pending: %s", error)
            except Exception as error:
                logging.warning("account refresh failed: %s", error)

    def preheat(self) -> dict[str, Any]:
        blocks = self.rpc.verify()
        code_calls = [
            ("eth_getCode", [self.settings.factory, "latest"]),
            ("eth_getCode", [self.settings.router, "latest"]),
            ("eth_getCode", [self.settings.quoter, "latest"]),
            ("eth_getCode", [USDC_ADDRESS, "latest"]),
            (
                "eth_call",
                [
                    {
                        "to": self.settings.router,
                        "data": _hex_data(_selector("factory()")),
                    },
                    "latest",
                ],
            ),
            (
                "eth_call",
                [
                    {
                        "to": self.settings.quoter,
                        "data": _hex_data(_selector("factory()")),
                    },
                    "latest",
                ],
            ),
            (
                "eth_call",
                [
                    {
                        "to": USDC_ADDRESS,
                        "data": _hex_data(_selector("decimals()")),
                    },
                    "latest",
                ],
            ),
        ]
        _client, values = self.rpc.first_batch(code_calls)
        identities = (
            ("V3 factory", values[0], FACTORY_CODE_HASH),
            ("V3 router", values[1], ROUTER_CODE_HASH),
            ("V3 quoter", values[2], QUOTER_CODE_HASH),
            ("USDC", values[3], USDC_CODE_HASH),
        )
        for name, runtime_code, expected_hash in identities:
            if str(runtime_code) in {"", "0x", "0x0"}:
                raise SniperError(f"configured {name} has no code")
            if _runtime_code_hash(runtime_code) != expected_hash:
                raise SniperError(
                    f"configured {name} runtime code hash changed"
                )
        router_factory = decode_address(values[4])
        if router_factory.lower() != self.settings.factory.lower():
            raise SniperError("router factory() does not match configured factory")
        quoter_factory = decode_address(values[5])
        if quoter_factory.lower() != self.settings.factory.lower():
            raise SniperError("quoter factory() does not match configured factory")
        if decode_uint256_word(values[6]) != 6:
            raise SniperError("configured Arc USDC decimals changed")
        self.refresh_hot_state()
        self._refresh_thread = threading.Thread(
            target=self._refresh_loop,
            name="arc-account-refresh",
            daemon=True,
        )
        self._refresh_thread.start()
        hot = self.hot_state()
        return {
            "blocks": blocks,
            "wallet": self.wallet_address,
            "balance_raw": hot["balance_raw"],
            "allowance_raw": hot["allowance_raw"],
            "live": self.settings.live,
        }

    def find_route(self, token: str) -> tuple[str, int, int]:
        pool_calls = [
            encode_get_pool(token, fee, self.settings.factory)
            for fee in self.settings.fee_tiers
        ]
        deadline = time.monotonic() + self.settings.route_wait_ms / 1_000
        if not self.settings.use_quoter:
            while True:
                futures = {
                    self.rpc._executor.submit(
                        client.batch, pool_calls
                    ): client
                    for client in self.rpc.clients
                }
                for future in concurrent.futures.as_completed(futures):
                    try:
                        pools = future.result()
                    except Exception:
                        continue
                    for fee, raw_pool in zip(
                        self.settings.fee_tiers, pools
                    ):
                        pool = decode_address(raw_pool)
                        if pool.lower() != ZERO_ADDRESS:
                            return pool, fee, 0
                if time.monotonic() >= deadline:
                    break
                STOP_REQUESTED.wait(0.05)
            raise RouteNotFound(
                "no Arc V3 USDC pool found for configured fee tiers"
            )

        quote_calls = [
            encode_quote_exact_input_single(
                token=token,
                fee=fee,
                amount_in=self.settings.buy_amount_raw,
                quoter=self.settings.quoter,
            )
            for fee in self.settings.fee_tiers
        ]
        calls = pool_calls + quote_calls
        tier_count = len(self.settings.fee_tiers)
        while True:
            futures = {
                self.rpc._executor.submit(
                    client.batch_tolerant, calls
                ): client
                for client in self.rpc.clients
            }
            for future in concurrent.futures.as_completed(futures):
                try:
                    values = future.result()
                except Exception:
                    continue
                pools = values[:tier_count]
                quotes = values[tier_count:]
                viable: list[tuple[int, str, int]] = []
                for fee, raw_pool, raw_quote in zip(
                    self.settings.fee_tiers, pools, quotes
                ):
                    if raw_pool is None or raw_quote is None:
                        continue
                    pool = decode_address(raw_pool)
                    if pool.lower() == ZERO_ADDRESS:
                        continue
                    try:
                        amount_out = decode_uint256_word(raw_quote)
                    except SniperError:
                        continue
                    if amount_out <= 0:
                        continue
                    viable.append((amount_out, pool, fee))
                if viable:
                    amount_out, pool, fee = max(
                        viable, key=lambda item: item[0]
                    )
                    return pool, fee, amount_out
            if time.monotonic() >= deadline:
                break
            STOP_REQUESTED.wait(0.05)
        raise RouteNotFound(
            "no Arc V3 USDC pool found for configured fee tiers"
        )

    def _fee_fields(
        self, gas_price: int, replacement_index: int = 0
    ) -> dict[str, int]:
        maximum = max(
            self.settings.max_fee_floor_wei,
            int(gas_price)
            * int(self.settings.gas_multiplier_bps)
            // 10_000,
        )
        priority = self.settings.priority_fee_wei
        for _ in range(max(0, int(replacement_index))):
            maximum = (
                maximum * self.settings.gas_retry_bump_bps + 9_999
            ) // 10_000
            priority = (
                priority * self.settings.gas_retry_bump_bps + 9_999
            ) // 10_000
            maximum = (
                (maximum + 999_999_999) // 1_000_000_000
            ) * 1_000_000_000
            priority = (
                (priority + 999_999_999) // 1_000_000_000
            ) * 1_000_000_000
        maximum = max(maximum, priority)
        return {
            "type": 2,
            "maxFeePerGas": maximum,
            "maxPriorityFeePerGas": priority,
        }

    def _wait_for_receipt(
        self,
        transaction_hashes: Iterable[str],
        nonce: int,
        wait_ms: int,
    ) -> tuple[dict[str, Any] | None, str]:
        hashes = tuple(transaction_hashes)
        deadline = time.monotonic() + max(0, wait_ms) / 1_000
        poll_seconds = self.settings.receipt_poll_ms / 1_000
        while not STOP_REQUESTED.is_set():
            receipt = self.rpc.first_receipt(hashes)
            if receipt is not None:
                return receipt, "receipt"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            STOP_REQUESTED.wait(min(poll_seconds, remaining))
        receipt = self.rpc.first_receipt(hashes)
        if receipt is not None:
            return receipt, "receipt"
        try:
            if self.rpc.latest_nonce(self.wallet_address) > int(nonce):
                return None, "nonce_consumed"
        except Exception as error:
            logging.warning("latest nonce check failed: %s", error)
        return None, "timeout"

    @staticmethod
    def _apply_receipt(
        record: dict[str, Any], receipt: dict[str, Any]
    ) -> None:
        receipt_status = _hex_int(receipt.get("status", "0x0"))
        record["receipt_status"] = receipt_status
        record["receipt_block"] = _hex_int(
            receipt.get("blockNumber", "0x0")
        )
        record["mined_tx_hash"] = str(
            receipt.get("transactionHash", "")
        )
        record["status"] = "confirmed" if receipt_status == 1 else "reverted"
        record["confirmed_at"] = time.time()

    def _broadcast_with_replacements(
        self,
        transaction: dict[str, Any],
        gas_price: int,
        record: dict[str, Any],
    ) -> dict[str, Any]:
        if self.account is None:
            raise SniperError("live wallet key is not loaded")
        nonce = int(transaction["nonce"])
        immutable_keys = (
            "chainId",
            "nonce",
            "gas",
            "to",
            "value",
            "data",
        )
        immutable = {key: transaction[key] for key in immutable_keys}
        variants: list[dict[str, Any]] = []
        hashes: list[str] = []
        accepted_any = False

        for replacement_index in range(
            self.settings.gas_retry_attempts
        ):
            candidate = dict(transaction)
            candidate.update(
                self._fee_fields(gas_price, replacement_index)
            )
            if any(
                candidate.get(key) != value
                for key, value in immutable.items()
            ):
                raise SniperError(
                    "replacement changed a transaction invariant"
                )
            signed = self.account.sign_transaction(candidate)
            raw = self._raw_transaction(signed)
            expected = "0x" + bytes(signed.hash).hex()
            hashes.append(expected)
            variant = {
                "index": replacement_index,
                "tx_hash": expected,
                "raw_transaction": _hex_data(raw),
                "max_fee_per_gas": candidate["maxFeePerGas"],
                "max_priority_fee_per_gas": candidate[
                    "maxPriorityFeePerGas"
                ],
                "signed_at": time.time(),
            }
            variants.append(variant)
            record["variants"] = variants
            record["tx_hashes"] = list(hashes)
            record["tx_hash"] = expected
            record["raw_transaction"] = variant["raw_transaction"]
            record["status"] = "signed"
            self.state.save()

            try:
                self.rpc.broadcast(raw, expected)
            except Exception as error:
                variant["broadcast_error"] = str(error)[:500]
                record["error"] = (
                    f"broadcast variant {replacement_index} uncertain: "
                    f"{error}"
                )[:500]
            else:
                variant["broadcast_at"] = time.time()
                record["status"] = "broadcast"
                record.pop("error", None)
                if not accepted_any:
                    self.reserve_nonce(nonce)
                accepted_any = True
            self.state.save()

            wait_ms = (
                self.settings.gas_retry_wait_ms
                + replacement_index * 250
            )
            receipt, outcome = self._wait_for_receipt(
                hashes, nonce, wait_ms
            )
            if receipt is not None:
                self._apply_receipt(record, receipt)
                self.state.save()
                return record
            if outcome == "nonce_consumed":
                record["status"] = "nonce_consumed_unknown"
                record["error"] = (
                    "latest nonce advanced without a receipt for any known "
                    "transaction hash; refusing a new nonce"
                )
                self.state.save()
                return record

        record["status"] = (
            "broadcast_pending" if accepted_any else "signed"
        )
        record["error"] = (
            "no receipt after same-nonce gas replacements; no new nonce "
            "will be used"
        )
        self.state.save()
        return record

    def _build_swap(
        self,
        token: str,
        fee: int,
        hot: dict[str, int],
        min_out_raw: int,
    ) -> dict[str, Any]:
        return {
            "chainId": CHAIN_ID,
            "nonce": hot["nonce"],
            "gas": self.settings.gas_limit,
            "to": self.settings.router,
            "value": 0,
            "data": encode_exact_input_single(
                token_out=token,
                fee=fee,
                recipient=self.wallet_address,
                amount_in=self.settings.buy_amount_raw,
                min_amount_out=min_out_raw,
            ),
            **self._fee_fields(hot["gas_price"]),
        }

    @staticmethod
    def _raw_transaction(signed: Any) -> bytes:
        value = getattr(
            signed,
            "raw_transaction",
            getattr(signed, "rawTransaction", None),
        )
        if value is None:
            raise SniperError("eth-account did not return raw transaction")
        return bytes(value)

    def _resume_record(self, record: dict[str, Any]) -> dict[str, Any]:
        hashes = [
            str(value)
            for value in record.get("tx_hashes", [])
            if str(value).startswith("0x")
        ]
        if not hashes and str(record.get("tx_hash", "")).startswith("0x"):
            hashes.append(str(record["tx_hash"]))
        receipt = self.rpc.first_receipt(hashes)
        if receipt is not None:
            self._apply_receipt(record, receipt)
            self.state.save()
            return record

        raw_hex = str(record.get("raw_transaction", ""))
        expected = str(record.get("tx_hash", ""))
        if (
            raw_hex.startswith("0x")
            and len(raw_hex) > 2
            and expected.startswith("0x")
        ):
            try:
                self.rpc.broadcast(bytes.fromhex(raw_hex[2:]), expected)
            except Exception as error:
                record["error"] = (
                    "same signed transaction rebroadcast pending: "
                    + str(error)
                )[:500]
            else:
                record["status"] = "broadcast_pending"
                record["rebroadcast_at"] = time.time()
                self.reserve_nonce(int(record.get("nonce", 0)))
                record.pop("error", None)
            self.state.save()

        receipt, outcome = self._wait_for_receipt(
            hashes,
            int(record.get("nonce", 0)),
            self.settings.gas_retry_wait_ms,
        )
        if receipt is not None:
            self._apply_receipt(record, receipt)
        elif outcome == "nonce_consumed":
            record["status"] = "nonce_consumed_unknown"
            record["error"] = (
                "latest nonce advanced without a known receipt; refusing "
                "a new nonce"
            )
        self.state.save()
        return record

    def prepare_allowance(self) -> str:
        if not self.settings.live:
            raise SniperError("allowance preparation requires live mode")
        if self.account is None:
            raise SniperError("live wallet key is not loaded")
        with self._trigger_lock:
            self.refresh_hot_state()
            hot = self.hot_state()
            if hot["allowance_raw"] >= self.settings.buy_amount_raw:
                return ""

            existing = self.state.data.get("allowance_repair")
            if isinstance(existing, dict) and str(
                existing.get("status", "")
            ) in {"signed", "broadcast", "broadcast_pending"}:
                self._resume_record(existing)
                self.refresh_hot_state()
                hot = self.hot_state()
                if hot["allowance_raw"] >= self.settings.buy_amount_raw:
                    return str(
                        existing.get("mined_tx_hash")
                        or existing.get("tx_hash")
                        or ""
                    )
                if str(existing.get("status", "")) in {
                    "signed",
                    "broadcast",
                    "broadcast_pending",
                }:
                    raise FundingPending(
                        "fixed-router USDC approval is still pending"
                    )

            transaction = {
                "chainId": CHAIN_ID,
                "nonce": hot["nonce"],
                "gas": 120_000,
                "to": USDC_ADDRESS,
                "value": 0,
                "data": encode_approve(
                    self.settings.router, self.settings.buy_amount_raw
                ),
                **self._fee_fields(hot["gas_price"]),
            }
            if (
                transaction["to"].lower() != USDC_ADDRESS.lower()
                or transaction["data"]
                != encode_approve(
                    self.settings.router, self.settings.buy_amount_raw
                )
            ):
                raise SniperError("approval transaction invariant failed")
            record: dict[str, Any] = {
                "kind": "allowance_repair",
                "status": "candidate",
                "nonce": transaction["nonce"],
                "spender": self.settings.router,
                "amount_raw": self.settings.buy_amount_raw,
                "started_at": time.time(),
            }
            self.state.data["allowance_repair"] = record
            self.state.save()
            self._broadcast_with_replacements(
                transaction, hot["gas_price"], record
            )
            if record["status"] == "reverted":
                raise SniperError("fixed-router USDC approval reverted")
            if record["status"] != "confirmed":
                raise FundingPending(
                    "fixed-router USDC approval has no confirmed receipt yet"
                )
            self.refresh_hot_state()
            hot = self.hot_state()
            if hot["allowance_raw"] < self.settings.buy_amount_raw:
                raise FundingPending(
                    "approval confirmed but allowance is not visible yet"
                )
            return str(
                record.get("mined_tx_hash")
                or record.get("tx_hash")
                or ""
            )

    def trigger(self, token: str, *, source: str = "content") -> dict[str, Any]:
        token = to_checksum_address(token)
        if token.lower() in {ZERO_ADDRESS, USDC_ADDRESS.lower()}:
            raise SniperError("refusing zero/USDC as output token")
        with self._trigger_lock:
            attempts = self.state.data.setdefault("attempts", {})
            existing = attempts.get(token.lower())
            if isinstance(existing, dict):
                prior_status = str(existing.get("status", ""))
                if prior_status in {
                    "confirmed",
                    "reverted",
                    "broadcast_pending",
                    "nonce_consumed_unknown",
                }:
                    return dict(existing)
                if prior_status in {"signed", "broadcast"}:
                    if not self.settings.live:
                        return dict(existing)
                    self._resume_record(existing)
                    return dict(existing)
                terminal: set[str] = set()
                if not self.settings.live:
                    terminal.add("dry_run")
                if prior_status in terminal:
                    return dict(existing)
            started = time.perf_counter()
            record: dict[str, Any] = {
                "token": token,
                "source": source,
                "status": "candidate",
                "detected_at": time.time(),
            }
            attempts[token.lower()] = record
            self.state.save()
            try:
                pool, fee, quoted_out_raw = self.find_route(token)
                min_out_raw = self.settings.min_out_raw
                if self.settings.use_quoter:
                    min_out_raw = max(
                        min_out_raw,
                        quoted_out_raw
                        * (10_000 - self.settings.slippage_bps)
                        // 10_000,
                    )
                record.update(
                    {
                        "pool": pool,
                        "fee": fee,
                        "route_ms": round(
                            (time.perf_counter() - started) * 1_000, 2
                        ),
                    }
                )
                hot = self.hot_state()
                if self.settings.live:
                    required_balance = self.required_balance_raw(hot)
                    if hot["balance_raw"] < required_balance:
                        raise FundingPending(
                            "waiting for configured USDC plus gas headroom"
                        )
                    if hot["allowance_raw"] < self.settings.buy_amount_raw:
                        approval_hash = self.prepare_allowance()
                        record["approval_tx_hash"] = approval_hash
                        hot = self.hot_state()
                        if (
                            hot["allowance_raw"]
                            < self.settings.buy_amount_raw
                        ):
                            raise FundingPending(
                                "fixed-router USDC approval is pending"
                            )
                    if hot["age_ms"] > self.settings.account_refresh_ms * 3:
                        raise SniperError("cached nonce/gas state is stale")
                transaction = self._build_swap(
                    token, fee, hot, min_out_raw
                )
                record["build_ms"] = round(
                    (time.perf_counter() - started) * 1_000, 2
                )
                record["nonce"] = transaction["nonce"]
                record["amount_in_raw"] = self.settings.buy_amount_raw
                if self.settings.use_quoter:
                    record["quoted_out_raw"] = quoted_out_raw
                record["min_out_raw"] = min_out_raw
                record["use_quoter"] = self.settings.use_quoter
                if not self.settings.live:
                    record["status"] = "dry_run"
                    record["total_ms"] = round(
                        (time.perf_counter() - started) * 1_000, 2
                    )
                    return dict(record)
                if self.account is None:
                    raise SniperError("live wallet key is not loaded")
                self._broadcast_with_replacements(
                    transaction, hot["gas_price"], record
                )
                record["total_ms"] = round(
                    (time.perf_counter() - started) * 1_000, 2
                )
                return dict(record)
            except FundingPending as error:
                record["status"] = "funding_pending"
                record["error"] = str(error)[:500]
                record["total_ms"] = round(
                    (time.perf_counter() - started) * 1_000, 2
                )
                raise
            except RouteNotFound as error:
                record["status"] = "route_pending"
                record["error"] = str(error)[:500]
                record["total_ms"] = round(
                    (time.perf_counter() - started) * 1_000, 2
                )
                raise
            except BroadcastUncertain:
                raise
            except Exception as error:
                record["status"] = "failed"
                record["error"] = str(error)[:500]
                record["total_ms"] = round(
                    (time.perf_counter() - started) * 1_000, 2
                )
                raise
            finally:
                self.state.save()

    def notify(self, record: dict[str, Any]) -> None:
        if not self.settings.pushplus_token:
            return
        status = str(record.get("status", "unknown"))
        token = str(record.get("token", ""))
        title = f"[CatBat 狙击] {status}: {token}"
        content = "\n".join(
            [
                f"- CA：`{token}`",
                f"- 状态：`{status}`",
                f"- 钱包：`{self.wallet_address}`",
                f"- Pool：`{record.get('pool', '')}`",
                f"- Fee：`{record.get('fee', '')}`",
                f"- 金额：`{record.get('amount_in_raw', 0)}` raw USDC",
                f"- 交易：`{record.get('tx_hash', '')}`",
                f"- 延迟：`{record.get('total_ms', '')} ms`",
                f"- 错误：{record.get('error', '')}",
            ]
        )
        # Keep source ASCII-only here so deployment through Windows/OpenSSH cannot
        # corrupt the Chinese PushPlus labels.
        title = f"[CatBat \u72d9\u51fb] {status}: {token}"
        content = "\n".join(
            [
                f"- CA\uff1a`{token}`",
                f"- \u72b6\u6001\uff1a`{status}`",
                f"- \u94b1\u5305\uff1a`{self.wallet_address}`",
                f"- Pool\uff1a`{record.get('pool', '')}`",
                f"- Fee\uff1a`{record.get('fee', '')}`",
                f"- \u91d1\u989d\uff1a`{record.get('amount_in_raw', 0)}` raw USDC",
                f"- \u4ea4\u6613\uff1a`{record.get('tx_hash', '')}`",
                f"- \u5ef6\u8fdf\uff1a`{record.get('total_ms', '')} ms`",
                f"- \u9519\u8bef\uff1a{record.get('error', '')}",
            ]
        )
        body = json.dumps(
            {
                "token": self.settings.pushplus_token,
                "title": title,
                "content": content,
                "template": "markdown",
            },
            ensure_ascii=False,
        ).encode("utf-8")
        request = urllib.request.Request(
            self.settings.pushplus_url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=6) as response:
                response.read(16 * 1024)
        except Exception as error:
            logging.warning("PushPlus failed: %s", error)

    def _x_bridge_loop(self) -> None:
        seen: set[str] = set()
        started_at = int(time.time())
        interval = self.settings.x_bridge_poll_ms / 1_000
        connected_logged = False
        last_error_log = 0.0
        while not STOP_REQUESTED.is_set():
            cycle_started = time.monotonic()
            try:
                posts = self.x_bridge.fetch()
                if not connected_logged:
                    logging.info(
                        "local X bridge connected account=@%s user_id=%s",
                        self.settings.x_username,
                        self.settings.x_user_id,
                    )
                    connected_logged = True
                cutoff = started_at - self.settings.x_backfill_seconds
                for post in reversed(posts):
                    if post.post_id in seen:
                        continue
                    seen.add(post.post_id)
                    if post.created_at >= cutoff:
                        self._on_x_post(post)
                if len(seen) > 10_000:
                    current_ids = {post.post_id for post in posts}
                    seen.intersection_update(current_ids)
            except Exception as error:
                now = time.monotonic()
                if now - last_error_log >= 10:
                    logging.warning("local X bridge failed: %s", error)
                    last_error_log = now
            remaining = interval - (time.monotonic() - cycle_started)
            STOP_REQUESTED.wait(max(0.01, remaining))

    def _on_x_post(self, post: SocialPost) -> None:
        if (
            post.author.casefold() != self.settings.x_username.casefold()
            or post.author_id != self.settings.x_user_id
            or post.is_repost
        ):
            if (
                post.author.casefold()
                == self.settings.x_username.casefold()
                and post.author_id != self.settings.x_user_id
            ):
                logging.warning(
                    "official X handle arrived with wrong/missing user id; "
                    "refusing post=%s user_id=%s",
                    post.post_id,
                    post.author_id or "missing",
                )
            return
        ignored = {
            ZERO_ADDRESS.lower(),
            USDC_ADDRESS.lower(),
            self.settings.factory.lower(),
            self.settings.router.lower(),
            self.settings.quoter.lower(),
        }
        candidates: list[str] = []
        for raw_address in ADDRESS_RE.findall(post.text):
            address = to_checksum_address(raw_address)
            if (
                address.lower() not in ignored
                and address.lower()
                not in {value.lower() for value in candidates}
            ):
                candidates.append(address)
        if len(candidates) != 1:
            if len(candidates) > 1:
                logging.warning(
                    "official X post has multiple unknown addresses; "
                    "refusing ambiguous CA post_id=%s",
                    post.post_id,
                )
            return
        address = candidates[0]
        post_key = f"{self.settings.x_user_id}:{post.post_id}"
        seen_posts = self.state.data.setdefault("seen_x_posts", {})
        if isinstance(seen_posts, dict) and post_key in seen_posts:
            self._schedule_retry(address, f"x:{post.post_id}")
            return
        if isinstance(seen_posts, dict):
            seen_posts[post_key] = {
                "ca": address,
                "seen_at": time.time(),
            }
            if len(seen_posts) > 1_000:
                oldest = sorted(
                    seen_posts,
                    key=lambda key: float(
                        seen_posts[key].get("seen_at", 0)
                    ),
                )[: len(seen_posts) - 1_000]
                for key in oldest:
                    seen_posts.pop(key, None)
        self.state.data["last_x_post_id"] = post.post_id
        self.state.data["last_x_post_url"] = post.url
        self.state.save()
        try:
            record = self.trigger(
                address, source=f"x:{post.post_id}"
            )
        except Exception as error:
            record = dict(
                self.state.data.get("attempts", {}).get(
                    address.lower(), {}
                )
            )
            self._schedule_retry(address, f"x:{post.post_id}")
            logging.error(
                "X trigger failed ca=%s post=%s error=%s",
                address,
                post.post_id,
                error,
            )
        else:
            if str(record.get("status", "")) in {
                "route_pending",
                "funding_pending",
                "signed",
                "broadcast",
            }:
                self._schedule_retry(address, f"x:{post.post_id}")
            logging.warning(
                "X trigger complete ca=%s post=%s status=%s total_ms=%s",
                address,
                post.post_id,
                record.get("status"),
                record.get("total_ms"),
            )
        threading.Thread(
            target=self.notify,
            args=(record,),
            name="catbat-x-pushplus",
            daemon=True,
        ).start()

    def _schedule_retry(self, token: str, source: str) -> None:
        key = token.lower()
        with self._retry_lock:
            if key in self._retry_tokens:
                return
            self._retry_tokens.add(key)
        threading.Thread(
            target=self._retry_candidate,
            args=(token, source),
            name="catbat-trigger-retry",
            daemon=True,
        ).start()

    def _retry_candidate(self, token: str, source: str) -> None:
        key = token.lower()
        try:
            while not STOP_REQUESTED.wait(0.25):
                existing = self.state.data.get("attempts", {}).get(key, {})
                status = (
                    str(existing.get("status", ""))
                    if isinstance(existing, dict)
                    else ""
                )
                if status not in {
                    "route_pending",
                    "funding_pending",
                    "signed",
                    "broadcast",
                }:
                    return
                try:
                    record = self.trigger(token, source=source)
                except (FundingPending, RouteNotFound, BroadcastUncertain):
                    continue
                except Exception as error:
                    logging.error(
                        "background trigger retry stopped ca=%s error=%s",
                        token,
                        error,
                    )
                    return
                if str(record.get("status", "")) not in {
                    "route_pending",
                    "funding_pending",
                    "signed",
                    "broadcast",
                }:
                    threading.Thread(
                        target=self.notify,
                        args=(record,),
                        name="catbat-retry-pushplus",
                        daemon=True,
                    ).start()
                    return
        finally:
            with self._retry_lock:
                self._retry_tokens.discard(key)

    def run(self) -> None:
        preheat = self.preheat()
        logging.info(
            "preheated wallet=%s live=%s balance_raw=%s allowance_raw=%s",
            preheat["wallet"],
            preheat["live"],
            preheat["balance_raw"],
            preheat["allowance_raw"],
        )
        hot_after_preheat = self.hot_state()
        required_balance = self.required_balance_raw(hot_after_preheat)
        if self.settings.live and (
            preheat["balance_raw"] < required_balance
            or preheat["allowance_raw"] < self.settings.buy_amount_raw
        ):
            logging.warning(
                "live watcher armed but waiting for funding/allowance: "
                "balance_raw=%s allowance_raw=%s required_balance_raw=%s "
                "required_allowance_raw=%s",
                preheat["balance_raw"],
                preheat["allowance_raw"],
                required_balance,
                self.settings.buy_amount_raw,
            )
        if (
            self.settings.live
            and preheat["balance_raw"] >= required_balance
            and preheat["allowance_raw"] < self.settings.buy_amount_raw
        ):
            try:
                approval_hash = self.prepare_allowance()
                logging.warning(
                    "fixed-router allowance repaired tx=%s",
                    approval_hash,
                )
            except Exception as error:
                logging.warning(
                    "startup allowance repair pending: %s", error
                )
        if self.settings.x_enabled:
            if self.x_stream.configured:
                try:
                    self.x_stream.configure_rules(STOP_REQUESTED)
                except Exception as error:
                    logging.warning(
                        "CatBat X rule sync failed: %s", error
                    )
            else:
                logging.warning(
                    "CatBat X rule sync disabled: TWITTERAPI_IO_KEY missing"
                )
            self._x_bridge_thread = threading.Thread(
                target=self._x_bridge_loop,
                name="catbat-local-x-bridge",
                daemon=True,
            )
            self._x_bridge_thread.start()
            logging.info(
                "official X bridge armed account=@%s user_id=%s",
                self.settings.x_username,
                self.settings.x_user_id,
            )
        last_address = str(self.state.data.get("last_official_ca", ""))
        first_fetch = True
        poll_seconds = self.settings.poll_ms / 1_000
        next_checkpoint = time.monotonic()
        while not STOP_REQUESTED.is_set():
            cycle_started = time.monotonic()
            try:
                address, ca_text = self.watcher.fetch()
                if address:
                    prior_attempt = (
                        self.state.data.get("attempts", {}).get(
                            address.lower(), {}
                        )
                    )
                    prior_status = (
                        str(prior_attempt.get("status", ""))
                        if isinstance(prior_attempt, dict)
                        else ""
                    )
                    hot_for_retry = self.hot_state()
                    funding_ready = (
                        hot_for_retry["balance_raw"]
                        >= self.required_balance_raw(hot_for_retry)
                        and hot_for_retry["allowance_raw"]
                        >= self.settings.buy_amount_raw
                    )
                    should_trigger = (
                        address.lower() != last_address.lower()
                        or prior_status == "route_pending"
                        or prior_status in {"signed", "broadcast"}
                        or (
                            prior_status == "funding_pending"
                            and funding_ready
                        )
                        or (
                            self.settings.live
                            and self.settings.buy_on_startup_ca
                            and prior_status == "dry_run"
                        )
                    )
                    if first_fetch and not self.settings.buy_on_startup_ca:
                        should_trigger = False
                    if should_trigger:
                        detected_started = time.perf_counter()
                        try:
                            record = self.trigger(address)
                        except Exception as error:
                            record = dict(
                                self.state.data.get("attempts", {}).get(
                                    address.lower(), {}
                                )
                            )
                            self._schedule_retry(address, "content")
                            logging.error(
                                "trigger failed ca=%s error=%s",
                                address,
                                error,
                            )
                        else:
                            logging.warning(
                                "trigger complete ca=%s status=%s total_ms=%s",
                                address,
                                record.get("status"),
                                record.get("total_ms"),
                            )
                        record.setdefault(
                            "detector_to_handler_ms",
                            round(
                                (
                                    time.perf_counter() - detected_started
                                )
                                * 1_000,
                                2,
                            ),
                        )
                        threading.Thread(
                            target=self.notify,
                            args=(record,),
                            name="catbat-pushplus",
                            daemon=True,
                        ).start()
                    last_address = address
                    self.state.data["last_official_ca"] = address
                    self.state.save()
                self.state.data["last_ca_text"] = ca_text[:500]
                self.state.data["last_check_at"] = time.time()
                if time.monotonic() >= next_checkpoint:
                    self.state.save()
                    next_checkpoint = time.monotonic() + 10
                first_fetch = False
            except Exception as error:
                logging.warning("content poll failed: %s", error)
            remaining = poll_seconds - (time.monotonic() - cycle_started)
            STOP_REQUESTED.wait(max(0.01, remaining))

    def close(self) -> None:
        self.x_stream.close()
        self.watcher.close()
        self.rpc.close()
        self._process_lock.close()


def _request_stop(_signum: int, _frame: Any) -> None:
    STOP_REQUESTED.set()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Low-latency CatBat CA watcher and Arc V3 sniper framework"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify RPC, router, wallet and balances, then exit.",
    )
    parser.add_argument(
        "--prepare",
        action="store_true",
        help="Send the exact USDC approval required for one configured buy.",
    )
    parser.add_argument(
        "--simulate-ca",
        default="",
        help="Run the route/build pipeline for one CA without broadcasting.",
    )
    return parser.parse_args()


def main() -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    args = parse_args()
    settings = Settings.from_env()
    sniper = ArcCatBatSniper(settings)
    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)
    try:
        preheat = sniper.preheat() if (args.check or args.prepare) else None
        if args.check:
            print(
                json.dumps(
                    preheat,
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0
        if args.prepare:
            tx_hash = sniper.prepare_allowance()
            print(
                json.dumps(
                    {
                        "prepared": True,
                        "approval_tx": tx_hash,
                        "wallet": sniper.wallet_address,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0
        if args.simulate_ca:
            if settings.live:
                raise SniperError("--simulate-ca requires ARC_CATBAT_LIVE=false")
            sniper.preheat()
            record = sniper.trigger(args.simulate_ca, source="simulation")
            print(json.dumps(record, ensure_ascii=False, sort_keys=True))
            return 0
        sniper.run()
        return 0
    finally:
        sniper.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        logging.error("fatal: %s", exc)
        raise SystemExit(1)
