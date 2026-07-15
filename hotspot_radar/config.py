from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .metadata import FLAP_UPLOAD_API
from .portal import FLAP_PORTAL_ADDRESS, FLAP_TAX_TOKEN_V3_IMPL, ROBINHOOD_CHAIN_ID


@dataclass(frozen=True)
class DetectionRules:
    freshness_seconds: int = 180
    candidate_retention_hours: int = 24
    variants_per_post: int = 1
    variant_interval_seconds: int = 30


@dataclass(frozen=True)
class HotspotSettings:
    interval_seconds: int = 5
    request_timeout_seconds: int = 20
    database_path: str = "data/hotspot_radar.db"
    wallet_registry_path: str = ".secrets/wallets/registry.json"
    x_api_base: str = "https://api.x.com"
    flap_upload_api: str = FLAP_UPLOAD_API
    flap_portal_address: str = FLAP_PORTAL_ADDRESS
    flap_tax_token_v3_impl: str = FLAP_TAX_TOKEN_V3_IMPL
    robinhood_chain_id: int = ROBINHOOD_CHAIN_ID
    initial_quote_wei: int = 1_000_000_000_000
    launch_tax_rate_bps: int = 200
    receipt_timeout_seconds: int = 90
    gas_limit_multiplier_bps: int = 12_000
    gas_price_multiplier_bps: int = 11_000
    priority_accounts: tuple[str, ...] = ()
    monitored_accounts: tuple[str, ...] = ()
    discovery_accounts: tuple[str, ...] = ()
    discovery_queries: tuple[str, ...] = ()
    rules: DetectionRules = field(default_factory=DetectionRules)

    @property
    def x_bearer_token(self) -> str:
        return os.getenv("X_BEARER_TOKEN", "").strip()

    @property
    def robinhood_wss_url(self) -> str:
        return os.getenv("ROBINHOOD_WSS_URL", "").strip()

    @property
    def wallet_keystore_password(self) -> str:
        return os.getenv("LAUNCH_KEYSTORE_PASSWORD", "").strip()

    @property
    def publish_mode(self) -> str:
        value = os.getenv("HOTSPOT_PUBLISH_MODE", "dry_run").strip().lower()
        return "portal" if value == "portal" else "dry_run"

    @property
    def live_publish_confirmed(self) -> bool:
        return os.getenv("HOTSPOT_LIVE_CONFIRMATION", "").strip() == (
            "I_UNDERSTAND_TOKEN_LAUNCH_IS_IRREVERSIBLE"
        )

    @property
    def live_publisher_configured(self) -> bool:
        return all(
            (
                self.publish_mode == "portal",
                self.live_publish_confirmed,
                bool(self.robinhood_wss_url),
                bool(self.wallet_keystore_password),
                Path(self.wallet_registry_path).is_file(),
            )
        )

    def public_dict(self) -> dict[str, Any]:
        return {
            "interval_seconds": self.interval_seconds,
            "request_timeout_seconds": self.request_timeout_seconds,
            "database_path": self.database_path,
            "robinhood_chain_id": self.robinhood_chain_id,
            "initial_quote_wei": self.initial_quote_wei,
            "launch_tax_rate_bps": self.launch_tax_rate_bps,
            "source_rule_count": len(self.x_stream_rule_specs()),
            "x_stream_configured": bool(self.x_bearer_token),
            "robinhood_wss_configured": bool(self.robinhood_wss_url),
            "publish_mode": self.publish_mode,
            "live_confirmation_configured": self.live_publish_confirmed,
            "live_publisher_configured": self.live_publisher_configured,
            "rules": asdict(self.rules),
        }

    @staticmethod
    def _account_rules(
        accounts: tuple[str, ...], channel: str, max_length: int = 450
    ) -> list[tuple[str, str]]:
        rules: list[tuple[str, str]] = []
        current: list[str] = []
        for raw_account in dict.fromkeys(accounts):
            account = raw_account.strip().lstrip("@")
            if not account:
                continue
            candidate = [*current, f"from:{account}"]
            value = f"({' OR '.join(candidate)})"
            if current and len(value) > max_length:
                rules.append(
                    (
                        f"({' OR '.join(current)})",
                        f"rb-launcher:{channel}:{len(rules)}",
                    )
                )
                current = [f"from:{account}"]
            else:
                current = candidate
        if current:
            rules.append(
                (
                    f"({' OR '.join(current)})",
                    f"rb-launcher:{channel}:{len(rules)}",
                )
            )
        return rules

    def x_stream_rule_specs(self) -> tuple[tuple[str, str], ...]:
        specs: list[tuple[str, str]] = []
        specs.extend(self._account_rules(self.priority_accounts, "priority"))
        specs.extend(self._account_rules(self.monitored_accounts, "monitored"))
        specs.extend(self._account_rules(self.discovery_accounts, "discovery_account"))
        specs.extend(
            (query, f"rb-launcher:discovery_query:{index}")
            for index, query in enumerate(self.discovery_queries)
            if query.strip()
        )
        return tuple(specs)

    def account_channels(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for channel, accounts in (
            ("priority", self.priority_accounts),
            ("monitored", self.monitored_accounts),
            ("discovery_account", self.discovery_accounts),
        ):
            for account in accounts:
                normalized = account.strip().lstrip("@").lower()
                if normalized:
                    result[normalized] = channel
        return result


def _tuple_strings(value: Any, fallback: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(value, list):
        return fallback
    return tuple(str(item).strip() for item in value if str(item).strip())


def load_hotspot_settings(path: str | Path | None = None) -> HotspotSettings:
    config_path = Path(path or os.getenv("HOTSPOT_CONFIG", "hotspot_config.json"))
    raw: dict[str, Any] = {}
    if config_path.exists():
        value = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("hotspot config must be a JSON object")
        raw = value

    base = HotspotSettings()
    rule_values = asdict(base.rules)
    rule_raw = raw.get("rules", {})
    if isinstance(rule_raw, dict):
        rule_values.update(
            {key: value for key, value in rule_raw.items() if key in rule_values}
        )
    rules = DetectionRules(**rule_values)
    if not 1 <= rules.variants_per_post <= 10:
        raise ValueError("rules.variants_per_post must be between 1 and 10")
    if rules.variant_interval_seconds < 0:
        raise ValueError("rules.variant_interval_seconds cannot be negative")

    scalar_names = {
        "interval_seconds",
        "request_timeout_seconds",
        "database_path",
        "wallet_registry_path",
        "x_api_base",
        "flap_upload_api",
        "flap_portal_address",
        "flap_tax_token_v3_impl",
        "robinhood_chain_id",
        "initial_quote_wei",
        "launch_tax_rate_bps",
        "receipt_timeout_seconds",
        "gas_limit_multiplier_bps",
        "gas_price_multiplier_bps",
    }
    values = {name: raw[name] for name in scalar_names if name in raw}
    for name in (
        "priority_accounts",
        "monitored_accounts",
        "discovery_accounts",
        "discovery_queries",
    ):
        values[name] = _tuple_strings(raw.get(name), getattr(base, name))

    environment_overrides = {
        "database_path": os.getenv("HOTSPOT_DATABASE_PATH", "").strip(),
        "wallet_registry_path": os.getenv("HOTSPOT_WALLET_REGISTRY", "").strip(),
        "flap_portal_address": os.getenv("FLAP_PORTAL_ADDRESS", "").strip(),
        "flap_tax_token_v3_impl": os.getenv("FLAP_TAX_TOKEN_V3_IMPL", "").strip(),
    }
    values.update({key: value for key, value in environment_overrides.items() if value})
    return HotspotSettings(**{**asdict(base), **values, "rules": rules})
