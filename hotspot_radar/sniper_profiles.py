from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from eth_utils import to_checksum_address


KNOWN_ROUTE_PROTOCOLS = ("v4", "v3", "v2")
LIVE_READY_ROUTE_PROTOCOLS = ("v4",)
KNOWN_SIGNAL_SOURCES = ("manual", "x", "noxa")
DEFAULT_SIGNAL_SOURCES = ("manual", "x")


def _unique_strings(values: Iterable[Any]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        item = str(value or "").strip()
        key = item.lower()
        if not item or key in seen:
            continue
        seen.add(key)
        result.append(item)
    return tuple(result)


def _sequence(value: Any, fallback: tuple[str, ...]) -> tuple[str, ...]:
    if value is None:
        return fallback
    if isinstance(value, str):
        values = value.split(",")
    elif isinstance(value, (tuple, list)):
        values = value
    else:
        raise ValueError("sniper profile sequence must be a list, tuple, or CSV string")
    result = _unique_strings(values)
    return result or fallback


def normalize_route_protocols(value: Any) -> tuple[str, ...]:
    protocols = tuple(
        item.lower() for item in _sequence(value, LIVE_READY_ROUTE_PROTOCOLS)
    )
    unknown = [item for item in protocols if item not in KNOWN_ROUTE_PROTOCOLS]
    if unknown:
        raise ValueError(f"unknown sniper route protocol: {', '.join(unknown)}")
    unavailable = [item for item in protocols if item not in LIVE_READY_ROUTE_PROTOCOLS]
    if unavailable:
        raise ValueError(
            "route protocol is not live-ready yet: "
            f"{', '.join(unavailable)}; currently only v4 is enabled"
        )
    return protocols


def normalize_signal_sources(value: Any) -> tuple[str, ...]:
    aliases = {
        "manual_ca": "manual",
        "x_account": "x",
        "x_accounts": "x",
        "twitter": "x",
    }
    sources = tuple(
        aliases.get(item.lower(), item.lower())
        for item in _sequence(value, DEFAULT_SIGNAL_SOURCES)
    )
    sources = tuple(dict.fromkeys(sources))
    unknown = [item for item in sources if item not in KNOWN_SIGNAL_SOURCES]
    if unknown:
        raise ValueError(f"unknown sniper signal source: {', '.join(unknown)}")
    return sources


@dataclass(frozen=True)
class RouteAdapterCapability:
    protocol: str
    enabled: bool
    live_ready: bool
    discovery: str
    execution: str
    note: str = ""

    def public_dict(self) -> dict[str, Any]:
        return {
            "protocol": self.protocol,
            "enabled": self.enabled,
            "live_ready": self.live_ready,
            "discovery": self.discovery,
            "execution": self.execution,
            "note": self.note,
        }


@dataclass(frozen=True)
class SniperProfile:
    profile_id: str
    chain_id: int
    chain_name: str
    native_symbol: str
    explorer_url: str
    wallet_slot: str
    quote_token: str
    quote_symbol: str
    quote_decimals: int
    route_protocols: tuple[str, ...]
    signal_sources: tuple[str, ...]
    monitored_accounts: tuple[str, ...]
    label: str = "Robinhood 通用狙击"
    platform: str = "generic"

    def route_adapters(self) -> tuple[RouteAdapterCapability, ...]:
        active = set(self.route_protocols)
        return (
            RouteAdapterCapability(
                protocol="v4",
                enabled="v4" in active,
                live_ready=True,
                discovery="Initialize + ModifyLiquidity subscription and bounded backfill",
                execution="Universal Router v4 with StateView active-liquidity check",
            ),
            RouteAdapterCapability(
                protocol="v3",
                enabled="v3" in active,
                live_ready="v3" in active,
                discovery=(
                    "PoolCreated subscription + factory getPool validation"
                    if "v3" in active
                    else "available in the dedicated NOXA profile"
                ),
                execution=(
                    "Universal Router v3 with pool-code and liquidity checks"
                    if "v3" in active
                    else "disabled"
                ),
                note=(
                    "dedicated WETH profile only"
                    if "v3" not in active
                    else "fee tier and quote asset are profile-bound"
                ),
            ),
            RouteAdapterCapability(
                protocol="v2",
                enabled=False,
                live_ready=False,
                discovery="event parser scaffolded",
                execution="disabled",
                note="requires reserve validation before live enablement",
            ),
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": self.profile_id,
            "label": self.label,
            "platform": self.platform,
            "chain": {
                "id": self.chain_id,
                "name": self.chain_name,
                "native_symbol": self.native_symbol,
                "explorer_url": self.explorer_url,
            },
            "wallet_slot": self.wallet_slot,
            "quote_asset": {
                "address": self.quote_token,
                "symbol": self.quote_symbol,
                "decimals": self.quote_decimals,
            },
            "route_order": list(self.route_protocols),
            "signal_sources": list(self.signal_sources),
            "monitored_accounts": list(self.monitored_accounts),
            "live_only": True,
            "capabilities": {
                "manual_ca": "manual" in self.signal_sources,
                "x_accounts": "x" in self.signal_sources,
                "noxa_factory": "noxa" in self.signal_sources,
                "preheat": True,
                "rpc_pacing": True,
                "receipt_reconciliation": True,
                "dry_run": False,
            },
            "route_adapters": [
                item.public_dict() for item in self.route_adapters()
            ],
        }


def sniper_profile_from_settings(settings: Any) -> SniperProfile:
    profile_id = str(
        getattr(settings, "sniper_profile_name", "robinhood-mainnet-v4")
        or "robinhood-mainnet-v4"
    ).strip()
    if not profile_id or len(profile_id) > 80:
        raise ValueError("sniper_profile_name must be 1-80 characters")

    quote_value = str(
        getattr(settings, "sniper_quote_token_address", "")
        or getattr(settings, "sniper_usdg_address", "")
    ).strip()
    try:
        quote_token = to_checksum_address(quote_value)
    except (TypeError, ValueError) as exc:
        raise ValueError("sniper quote token must be a valid EVM address") from exc
    if int(quote_token, 16) == 0:
        raise ValueError("sniper quote token cannot be the zero address")

    quote_symbol = str(
        getattr(settings, "sniper_quote_token_symbol", "USDG") or ""
    ).strip().upper()
    if not quote_symbol or len(quote_symbol) > 32:
        raise ValueError("sniper quote token symbol must be 1-32 characters")
    quote_decimals = int(getattr(settings, "sniper_quote_token_decimals", 6))
    if not 0 <= quote_decimals <= 30:
        raise ValueError("sniper quote token decimals must be between 0 and 30")

    chain_id = int(getattr(settings, "robinhood_chain_id", 4663))
    if chain_id <= 0:
        raise ValueError("sniper chain id must be positive")
    wallet_slot = str(
        getattr(settings, "sniper_wallet_slot", "wallet-01") or ""
    ).strip()
    if not wallet_slot:
        raise ValueError("sniper wallet slot cannot be empty")

    accounts = _unique_strings(
        str(item or "").strip().lstrip("@")
        for item in getattr(settings, "sniper_accounts", ())
    )
    return SniperProfile(
        profile_id=profile_id,
        chain_id=chain_id,
        chain_name="Robinhood Chain Mainnet",
        native_symbol=str(
            getattr(settings, "robinhood_native_symbol", "ETH") or "ETH"
        ).strip().upper(),
        explorer_url=str(
            getattr(settings, "robinhood_explorer_url", "") or ""
        ).strip(),
        wallet_slot=wallet_slot,
        quote_token=quote_token,
        quote_symbol=quote_symbol,
        quote_decimals=quote_decimals,
        route_protocols=normalize_route_protocols(
            getattr(settings, "sniper_route_protocols", LIVE_READY_ROUTE_PROTOCOLS)
        ),
        signal_sources=normalize_signal_sources(
            getattr(settings, "sniper_signal_sources", DEFAULT_SIGNAL_SOURCES)
        ),
        monitored_accounts=accounts,
    )


def noxa_profile_from_settings(settings: Any) -> SniperProfile:
    """Return the isolated WETH/v3 profile used by the NOXA adapter.

    The generic profile intentionally continues to reject v3 in
    ``normalize_route_protocols``.  This dedicated constructor is the only
    live-ready v3 entry point, which prevents a cached USDG raw amount or a
    stale v4 route from leaking into a WETH order.
    """

    try:
        quote_token = to_checksum_address(
            str(getattr(settings, "sniper_weth_address", ""))
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("NOXA WETH token must be a valid EVM address") from exc
    if int(quote_token, 16) == 0:
        raise ValueError("NOXA WETH token cannot be the zero address")

    chain_id = int(getattr(settings, "robinhood_chain_id", 4663))
    if chain_id <= 0:
        raise ValueError("sniper chain id must be positive")
    wallet_slot = str(
        getattr(settings, "sniper_wallet_slot", "wallet-01") or ""
    ).strip()
    if not wallet_slot:
        raise ValueError("sniper wallet slot cannot be empty")

    return SniperProfile(
        profile_id="noxa-v3-weth",
        chain_id=chain_id,
        chain_name="Robinhood Chain Mainnet",
        native_symbol=str(
            getattr(settings, "robinhood_native_symbol", "ETH") or "ETH"
        ).strip().upper(),
        explorer_url=str(
            getattr(settings, "robinhood_explorer_url", "") or ""
        ).strip(),
        wallet_slot=wallet_slot,
        quote_token=quote_token,
        quote_symbol="WETH",
        quote_decimals=18,
        route_protocols=("v3",),
        signal_sources=("manual", "x", "noxa"),
        monitored_accounts=("the_hood_father", "NoxaLaunchpad"),
        label="NOXA 首币 · WETH / v3",
        platform="noxa",
    )
