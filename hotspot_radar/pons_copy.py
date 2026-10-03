from __future__ import annotations

import hashlib
import json
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from eth_abi import decode

from .media_reference import ResolvedMediaReference, resolve_media_reference
from .models import Candidate, MediaAsset, SocialPost
from .portal_copy import PortalWssSubscriber
from .wss_rpc import WssRpcClient, WssRpcError


PONS_FACTORY_ADDRESS = "0xA5aAb3F0c6EeadF30Ef1D3Eb997108E976351feB"
TOKEN_LAUNCHED_TOPIC = (
    "0xdb51ea9ad51ab453a65a4cb7e60c3cb378c9501bb002609f8f97778fb6c4235a"
)
LAUNCH_TOKEN_SELECTOR = "686399cb"
TOKEN_LAUNCHED_DATA_TYPES = (
    "address",
    "address",
    "uint256",
    "uint256",
    "uint256",
    "uint256",
    "uint256",
)
LAUNCH_TOKEN_INPUT_TYPES = (
    "(string,string,string,string,(string,string,string,string,string),address)",
    "uint256",
    "uint256",
    "bytes32",
)


class PonsCopyError(RuntimeError):
    pass


@dataclass(frozen=True)
class PonsLaunchEvent:
    token: str
    deployer: str
    transaction_hash: str
    block_number: int
    log_index: int
    initial_buy_wei: int
    observed_at: int


@dataclass(frozen=True)
class PonsLaunch:
    token: str
    name: str
    symbol: str
    logo: str
    description: str
    deployer: str
    transaction_hash: str
    block_number: int
    launched_at: int
    initial_buy_wei: int
    social_urls: tuple[str, ...] = ()


@dataclass(frozen=True)
class PonsCopySignal:
    launch: PonsLaunch
    reasons: tuple[str, ...]
    triggered_at: int


def _rows(value: Any, *keys: str) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if not isinstance(value, dict):
        return []
    for key in keys:
        nested = value.get(key)
        if isinstance(nested, list):
            return [item for item in nested if isinstance(item, dict)]
    nested = value.get("data")
    if isinstance(nested, (dict, list)):
        return _rows(nested, *keys)
    return []


def _timestamp(value: Any) -> int:
    if isinstance(value, (int, float)):
        result = int(value)
        return result // 1_000 if result > 10_000_000_000 else result
    text = str(value or "").strip()
    if not text:
        return 0
    try:
        numeric = int(float(text))
        return numeric // 1_000 if numeric > 10_000_000_000 else numeric
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def _quantity(value: Any) -> int:
    if isinstance(value, int):
        return value
    text = str(value or "0").strip()
    return int(text, 16) if text.lower().startswith("0x") else int(text or "0")


def _topic_address(value: Any) -> str:
    text = str(value or "").lower().removeprefix("0x")
    if len(text) != 64:
        raise ValueError("indexed address topic must contain 32 bytes")
    return "0x" + text[-40:]


def decode_token_launched(row: dict[str, Any], *, observed_at: int) -> PonsLaunchEvent:
    topics = row.get("topics")
    if not isinstance(topics, list) or len(topics) < 4:
        raise ValueError("TokenLaunched log has incomplete topics")
    if str(topics[0]).lower() != TOKEN_LAUNCHED_TOPIC:
        raise ValueError("log is not a TokenLaunched event")
    data = str(row.get("data") or "")
    if not data.startswith("0x"):
        raise ValueError("TokenLaunched log has no data")
    values = decode(TOKEN_LAUNCHED_DATA_TYPES, bytes.fromhex(data[2:]))
    return PonsLaunchEvent(
        token=_topic_address(topics[1]),
        deployer=_topic_address(topics[2]),
        transaction_hash=str(row.get("transactionHash") or "").lower(),
        block_number=_quantity(row.get("blockNumber")),
        log_index=_quantity(row.get("logIndex")),
        initial_buy_wei=int(values[-1]),
        observed_at=int(observed_at),
    )


def decode_launch_token_input(value: Any) -> dict[str, Any]:
    raw = str(value or "").lower().removeprefix("0x")
    if len(raw) < 8 or raw[:8] != LAUNCH_TOKEN_SELECTOR:
        raise ValueError("transaction is not Pons launchToken")
    values = decode(LAUNCH_TOKEN_INPUT_TYPES, bytes.fromhex(raw[8:]))
    params = values[0]
    socials = tuple(str(item).strip() for item in params[4] if str(item).strip())
    return {
        "name": str(params[0]).strip()[:64],
        "symbol": str(params[1]).strip(" $")[:16],
        "logo": str(params[2]).strip(),
        "description": str(params[3]).strip()[:500],
        "social_urls": socials,
        "fee_wallet": str(params[5]).lower(),
        "launch_config_id": int(values[1]),
        "dex_id": int(values[2]),
    }


class PonsCopyMonitor:
    """Select fresh Pons launches by trusted deployer or launch-time initial buy."""

    def __init__(
        self,
        *,
        wss_url: str = "",
        api_base: str = "https://www.ponsfamily.com",
        factory_address: str = PONS_FACTORY_ADDRESS,
        chain_id: int = 4663,
        trusted_deployers: Iterable[str] = (),
        initial_buy_threshold_wei: int = 500_000_000_000_000_000,
        max_age_seconds: int = 30,
        timeout: int = 12,
        subscriber: Any | None = None,
        rpc: Any | None = None,
        fetch_json: Callable[[str], Any] | None = None,
    ) -> None:
        self.wss_url = str(wss_url or "").strip()
        self.api_base = str(api_base or "").strip().rstrip("/")
        self.factory_address = factory_address.lower()
        self.chain_id = int(chain_id)
        self.trusted_deployers = {
            str(item).strip().lower()
            for item in trusted_deployers
            if str(item).strip()
        }
        self.initial_buy_threshold_wei = max(0, int(initial_buy_threshold_wei))
        self.max_age_seconds = max(1, int(max_age_seconds))
        self.timeout = max(1, int(timeout))
        self.subscriber = subscriber or (
            PortalWssSubscriber(
                self.wss_url,
                portal_address=self.factory_address,
                chain_id=self.chain_id,
                timeout=self.timeout,
                topic=TOKEN_LAUNCHED_TOPIC,
                source_name="Pons copy",
            )
            if self.wss_url
            else None
        )
        self.rpc = rpc or (
            WssRpcClient(self.wss_url, timeout=self.timeout)
            if self.wss_url
            else None
        )
        self._fetch_json = fetch_json or self._request_json
        self._preflight_complete = False
        self._wss_ever_connected = False
        self._api_backfill_needed = True
        self._seen_tokens: set[str] = set()
        self._seen_order: deque[str] = deque()
        self._pending: dict[str, PonsLaunchEvent] = {}
        self.last_error = ""
        self.last_polled_at = 0
        self.last_event_at = 0
        self.last_signal_at = 0
        self.last_delivery_lag_seconds: int | None = None
        self.events_seen = 0
        self.events_selected = 0
        self.events_filtered = 0
        self.decode_errors = 0
        self.metadata_errors = 0
        self.signal_count = 0
        self.trusted_signal_count = 0
        self.large_buy_signal_count = 0
        self.wss_connections = 0
        self.wss_reconnects = 0
        self.wss_timeouts = 0
        self.api_gap_fills = 0
        self._transport = "wss_disconnected" if self.subscriber else "pons_api_poll"

    @property
    def uses_wss(self) -> bool:
        return self.subscriber is not None

    @property
    def configured(self) -> bool:
        return bool(
            self.factory_address
            and ((self.subscriber and self.rpc) or self.api_base)
        )

    def _request_json(self, path: str) -> Any:
        request = Request(
            f"{self.api_base}{path}",
            headers={
                "Accept": "application/json",
                "User-Agent": "Mozilla/5.0 HotspotRadar/1.0",
            },
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return json.load(response)
        except (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise PonsCopyError(str(exc)) from exc

    def preflight(self) -> dict[str, Any]:
        if not self.configured:
            raise PonsCopyError("Pons copy source is not configured")
        if not self._preflight_complete:
            if self.subscriber:
                self.subscriber.preflight()
                self._transport = "wss_disconnected"
            else:
                self._fetch_json("/api/pons-launches/latest?v=1")
                self._transport = "pons_api_poll"
            self._preflight_complete = True
        return {
            "chain_id": self.chain_id,
            "factory": self.factory_address,
            "transport": "wss_subscription" if self.uses_wss else self._transport,
        }

    def _selection_reasons(self, deployer: str, initial_buy_wei: int) -> tuple[str, ...]:
        reasons: list[str] = []
        if deployer.lower() in self.trusted_deployers:
            reasons.append("pons_trusted_deployer")
        if int(initial_buy_wei) >= self.initial_buy_threshold_wei:
            reasons.append("pons_initial_buy_gte_threshold")
        return tuple(reasons)

    def _remember(self, token: str) -> bool:
        key = token.lower()
        if key in self._seen_tokens:
            return False
        if len(self._seen_order) >= 8_192:
            oldest = self._seen_order.popleft()
            self._seen_tokens.discard(oldest)
        self._seen_order.append(key)
        self._seen_tokens.add(key)
        return True

    @staticmethod
    def _api_launch(row: dict[str, Any]) -> PonsLaunch | None:
        token = str(row.get("token") or row.get("tokenAddress") or "").strip().lower()
        launched_at = _timestamp(row.get("launchedAt") or row.get("createdAt"))
        name = str(row.get("name") or row.get("tokenName") or "").strip()[:64]
        symbol = str(row.get("symbol") or row.get("ticker") or "").strip(" $")[:16]
        if not token or not launched_at or not name or not symbol:
            return None
        social_urls = tuple(
            str(row.get(key) or "").strip()
            for key in ("twitter", "telegram", "discord", "website", "farcaster")
            if str(row.get(key) or "").strip()
        )
        return PonsLaunch(
            token=token,
            name=name,
            symbol=symbol,
            logo=str(row.get("logo") or row.get("image") or "").strip(),
            description=str(row.get("description") or "").strip()[:500],
            deployer=str(row.get("deployer") or row.get("creator") or "").strip().lower(),
            transaction_hash=str(
                row.get("transactionHash") or row.get("txHash") or ""
            ).strip().lower(),
            block_number=_quantity(row.get("blockNumber")),
            launched_at=launched_at,
            initial_buy_wei=_quantity(
                row.get("initialBuyWei") or row.get("initialBuyAmount")
            ),
            social_urls=social_urls,
        )

    def _launch_from_event(self, event: PonsLaunchEvent) -> PonsLaunch | None:
        if self.rpc is None:
            return None
        transaction = self.rpc.transaction(event.transaction_hash)
        if not transaction:
            return None
        target = str(transaction.get("to") or "").lower()
        if target and target != self.factory_address:
            raise ValueError("Pons launch transaction targets an unexpected contract")
        metadata = decode_launch_token_input(
            transaction.get("input") or transaction.get("data")
        )
        if not metadata["name"] or not metadata["symbol"]:
            raise ValueError("Pons launch transaction has no name or symbol")
        return PonsLaunch(
            token=event.token,
            name=str(metadata["name"]),
            symbol=str(metadata["symbol"]),
            logo=str(metadata["logo"]),
            description=str(metadata["description"]),
            deployer=event.deployer,
            transaction_hash=event.transaction_hash,
            block_number=event.block_number,
            launched_at=event.observed_at,
            initial_buy_wei=event.initial_buy_wei,
            social_urls=tuple(metadata["social_urls"]),
        )

    def _signal(self, launch: PonsLaunch, *, now: int) -> PonsCopySignal | None:
        reasons = self._selection_reasons(launch.deployer, launch.initial_buy_wei)
        if not reasons:
            self.events_filtered += 1
            return None
        if not self._remember(launch.token):
            return None
        self.events_selected += 1
        self.signal_count += 1
        self.last_signal_at = now
        if "pons_trusted_deployer" in reasons:
            self.trusted_signal_count += 1
        if "pons_initial_buy_gte_threshold" in reasons:
            self.large_buy_signal_count += 1
        return PonsCopySignal(launch=launch, reasons=reasons, triggered_at=now)

    def _api_signals(self, *, now: int) -> list[PonsCopySignal]:
        payload = self._fetch_json("/api/pons-launches/latest?v=1")
        signals: list[PonsCopySignal] = []
        for row in _rows(payload, "launches", "items", "results"):
            launch = self._api_launch(row)
            if launch is None:
                self.decode_errors += 1
                continue
            age = now - launch.launched_at
            if age < -5 or age > self.max_age_seconds:
                continue
            signal = self._signal(launch, now=now)
            if signal:
                signals.append(signal)
        return signals

    def _resolve_pending(self, *, now: int) -> list[PonsCopySignal]:
        signals: list[PonsCopySignal] = []
        for token, event in list(self._pending.items()):
            if now - event.observed_at > self.max_age_seconds:
                self._pending.pop(token, None)
                self.metadata_errors += 1
                continue
            try:
                launch = self._launch_from_event(event)
            except (TypeError, ValueError, WssRpcError):
                launch = None
            if launch is None:
                continue
            self._pending.pop(token, None)
            signal = self._signal(launch, now=now)
            if signal:
                signals.append(signal)
        return signals

    def poll(self, *, now: int | None = None) -> tuple[PonsCopySignal, ...]:
        observed_at = int(now or time.time())
        self.preflight()
        signals: list[PonsCopySignal] = []
        if not self.uses_wss:
            signals.extend(self._api_signals(now=observed_at))
            self.last_polled_at = observed_at
            self.last_error = ""
            return tuple(signals)

        if not bool(getattr(self.subscriber, "connected", False)):
            reconnecting = self._wss_ever_connected
            self.subscriber.connect()
            self.wss_connections += 1
            if reconnecting:
                self.wss_reconnects += 1
            self._wss_ever_connected = True
            self._api_backfill_needed = True
            self._transport = "wss_subscription"

        if self._api_backfill_needed and self.api_base:
            signals.extend(self._api_signals(now=observed_at))
            self.api_gap_fills += 1
            self._api_backfill_needed = False

        row = self.subscriber.receive(timeout=1.0)
        if row is None:
            self.wss_timeouts += 1
        elif not bool(row.get("removed", False)):
            self.events_seen += 1
            try:
                event = decode_token_launched(row, observed_at=observed_at)
            except (TypeError, ValueError):
                self.decode_errors += 1
            else:
                self.last_event_at = observed_at
                self.last_delivery_lag_seconds = 0
                reasons = self._selection_reasons(
                    event.deployer,
                    event.initial_buy_wei,
                )
                if reasons:
                    self._pending.setdefault(event.token, event)
                else:
                    self.events_filtered += 1
        signals.extend(self._resolve_pending(now=observed_at))
        self.last_polled_at = observed_at
        self.last_error = ""
        return tuple(signals)

    def disconnect(self) -> None:
        if self.subscriber is not None:
            self.subscriber.disconnect()
        if self.rpc is not None:
            self.rpc.close()
        self._transport = "wss_disconnected" if self.uses_wss else "pons_api_poll"

    def close(self) -> None:
        self.disconnect()

    def state(self, *, enabled: bool, thread_alive: bool) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "enabled": bool(enabled),
            "thread_alive": bool(thread_alive),
            "transport": self._transport,
            "wss_primary": self.uses_wss,
            "wss_connected": bool(
                self.subscriber and getattr(self.subscriber, "connected", False)
            ),
            "wss_connections": self.wss_connections,
            "wss_reconnects": self.wss_reconnects,
            "wss_timeouts": self.wss_timeouts,
            "api_gap_fills": self.api_gap_fills,
            "factory": self.factory_address,
            "initial_buy_threshold_wei": self.initial_buy_threshold_wei,
            "initial_buy_operator": ">=",
            "trusted_deployer_count": len(self.trusted_deployers),
            "pending_metadata": len(self._pending),
            "events_seen": self.events_seen,
            "events_selected": self.events_selected,
            "events_filtered": self.events_filtered,
            "decode_errors": self.decode_errors,
            "metadata_errors": self.metadata_errors,
            "signal_count": self.signal_count,
            "trusted_signal_count": self.trusted_signal_count,
            "large_buy_signal_count": self.large_buy_signal_count,
            "last_polled_at": self.last_polled_at,
            "last_event_at": self.last_event_at,
            "last_signal_at": self.last_signal_at,
            "last_delivery_lag_seconds": self.last_delivery_lag_seconds,
            "last_error": self.last_error,
            "max_age_seconds": self.max_age_seconds,
            "mode": "trusted_or_initial_buy_exact_copy",
        }


def candidate_from_signal(
    signal: PonsCopySignal,
    *,
    media_resolver: Callable[[str], ResolvedMediaReference] = resolve_media_reference,
) -> Candidate:
    launch = signal.launch
    canonical_id = f"pons-copy:{launch.token.lower()}"
    media = media_resolver(launch.logo)
    image_url = media.image_url
    source_url = next(
        (url for url in launch.social_urls if url.startswith(("https://", "http://"))),
        f"https://www.ponsfamily.com/launchpad/{launch.token}",
    )
    media_assets = (
        (MediaAsset(media_type="photo", preview_url=image_url),)
        if image_url.startswith(("https://", "http://"))
        else ()
    )
    post = SocialPost(
        post_id=canonical_id,
        author=launch.deployer or "pons",
        text=(
            f"Pons source token {launch.name} (${launch.symbol}), "
            f"initial buy {launch.initial_buy_wei} wei"
        ),
        created_at=launch.launched_at,
        fetched_at=signal.triggered_at,
        url=source_url,
        media_urls=(image_url,) if image_url else (),
        media_assets=media_assets,
        source_kind="pons",
        source_channel="pons_copy",
        event_type="token_launched",
        token_address=launch.token,
        creator_address=launch.deployer,
        tx_hash=launch.transaction_hash,
    )
    variant = {
        "index": 1,
        "name": launch.name[:64],
        "symbol": launch.symbol[:16],
        "treatment": "pons_exact_source_copy",
        "image_strategy": "reuse_source_image",
        "delay_seconds": 0,
        "wave": 1,
        "wallet_position": 1,
        "heat_gate": "",
    }
    return Candidate(
        candidate_id=hashlib.sha256(canonical_id.encode("ascii")).hexdigest()[:20],
        title=f"Pons copy: {launch.name}"[:96],
        terms=(launch.name, launch.symbol, launch.token),
        state="ready",
        reasons=signal.reasons,
        source_posts=(post,),
        first_seen_at=signal.triggered_at,
        last_seen_at=signal.triggered_at,
        suggested_name=launch.name[:64],
        suggested_symbol=launch.symbol[:16],
        category="pons_copy",
        description=launch.description or f"Copied from Pons source {launch.token}",
        selected_image_url=image_url,
        selected_media_url=image_url,
        selected_media_type="photo" if image_url else "",
        source_media_url=media.source_url,
        media_status=media.status,
        media_error=media.error,
        image_strategy="reuse_source_image",
        auto_action="launch",
        canonical_post_id=canonical_id,
        source_token_address=launch.token,
        source_tx_hash=launch.transaction_hash,
        variant_plan=(variant,),
        variant_policy={
            "profile": "pons_exact_single",
            "wallet_count": 1,
            "cadence_seconds": [0],
            "variant_count": 1,
            "heat_gated_count": 0,
        },
    )
