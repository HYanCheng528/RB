from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .metadata import FLAP_UPLOAD_API
from .portal import (
    FLAP_PORTAL_ADDRESS,
    FLAP_TAX_TOKEN_V3_IMPL,
    ROBINHOOD_CHAIN_ID,
)


@dataclass(frozen=True)
class DetectionRules:
    freshness_seconds: int = 120
    engagement_window_seconds: int = 60
    engagement_repost_quote_delta: int = 20
    candidate_retention_hours: int = 24
    frontend_retention_hours: int = 2


@dataclass(frozen=True)
class HeatRules:
    early_delay_seconds: int = 25
    early_like_delta: int = 2
    early_spread_delta: int = 1
    early_absolute_likes: int = 3
    early_absolute_spread: int = 1
    sustained_delay_seconds: int = 90
    sustained_like_delta: int = 3
    sustained_spread_delta: int = 1
    sustained_absolute_likes: int = 6
    sustained_absolute_spread: int = 2
    absolute_max_age_seconds: int = 600


@dataclass(frozen=True)
class HotspotSettings:
    interval_seconds: int = 1
    account_poll_seconds: int = 5
    discovery_poll_seconds: int = 15
    trend_interval_seconds: int = 300
    request_timeout_seconds: int = 12
    database_path: str = "data/hotspot_radar.db"
    wallet_registry_path: str = ".secrets/wallets/registry.json"
    tikhub_api_base: str = "https://api.tikhub.io"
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
    funding_estimated_gas_units: int = 500_000
    funding_refresh_seconds: int = 30
    wallet_group_size: int = 10
    wallet_launch_limit: int = 40
    wallet_balance_public_rpc_url: str = "https://rpc.mainnet.chain.robinhood.com"
    wallet_balance_refresh_seconds: int = 60
    wallet_group_target_total_wei: int = 40_000_000_000_000_000
    queue_max_age_seconds: int = 300
    portal_copy_enabled: bool = False
    portal_copy_blockscout_url: str = "https://robinhoodchain.blockscout.com"
    portal_copy_public_rpc_url: str = "https://rpc.mainnet.chain.robinhood.com"
    portal_copy_poll_seconds: float = 1.0
    portal_copy_max_age_seconds: int = 120
    portal_copy_max_backfill_blocks: int = 600
    fast_accounts: tuple[str, ...] = (
        "vladtenev",
        "RobinhoodApp",
        "noxa_fi",
        "RobinhoodCrypto",
        "fern",
        "AskRobinhood",
    )
    watch_accounts: tuple[str, ...] = (
        "baijubhatt",
        "johannkerbrat",
        "RobinhoodApp_EU",
        "Robinhood_UK",
        "RobinhoodComms",
        "NoraChanTweets",
        "abhishekf96",
        "spintopeyronel",
        "jbmackenzie_",
        "patdunn",
        "grantbradford",
        "shivverma",
        "SteveQuirk_",
        "stephguildnyc",
        "drao",
        "DanGallagherDC",
        "TBsVersion",
        "cctdaniel",
        "GarretJShaw",
        "njmacrae",
        "azakharov",
        "lokpray",
        "YouTube",
        "elonmusk",
        "nikitabier",
        "CoinMarketCap",
        "WhiteHouse",
        "cz_binance",
        "Uniswap",
        "jason",
        "BloombergTV",
        "Breaking911",
        "collision",
        "Forbes",
        "spinor_",
        "seahood",
    )
    narrative_accounts: tuple[str, ...] = (
        "haze0x",
        "jambucke",
        "0xDeployer",
        "0x_dddT",
        "TheMisterTurtle",
        "DanielKuhn77510",
        "blknoiz06",
        "fadedentry",
        "devvydevzz",
        "ThePigSol",
        "SuperManToDev",
        "NeverhoodMeme",
        "0xNickSearch",
        "TheUniPcs",
        "Narra_Creator",
        "LevanInSolana",
        "M0ssBerry",
        "inversebrah",
        "ismsato",
        "whaleinsider",
        "kevincodex",
        "THETRENCHERYA",
        "Levin27sol",
        "bullishrunhood",
        "jewjo_exe",
        "NostaIgicGareth",
        "MemeCompanyRH",
        "cakalnews",
        "cateclub",
        "bingusdevss",
        "guangxi_cheng",
        "himgajria",
        "mayurisolss",
        "ponziflap",
        "Rainmaker1973",
        "TheRoaringKitty",
        "truth_terminal",
        "PRguitarman",
        "mrrayeechand",
        "Variety",
        "quantisthememe",
        "PMTrenches",
        "savtoshi",
        "idrawcooksfbs",
    )
    ecosystem_accounts: tuple[str, ...] = (
        "bankrbot",
        "flapdotsh",
        "TrenchToday01",
        "pumpfun",
        "gmgnapp001",
        "gmgnai",
        "ggdotxyz",
        "noxa_fi",
        "apedotstore",
        "Bitstamp",
        "WonderFi",
        "Bitbuy",
        "Coinsquare",
        "sherwood_news",
        "TradePMR",
    )
    always_three_accounts: tuple[str, ...] = (
        "vladtenev",
        "RobinhoodApp",
        "RobinhoodCrypto",
        "AskRobinhood",
        "baijubhatt",
        "johannkerbrat",
        "RobinhoodApp_EU",
        "Robinhood_UK",
        "RobinhoodComms",
        "NoraChanTweets",
        "abhishekf96",
        "spintopeyronel",
        "jbmackenzie_",
        "patdunn",
        "grantbradford",
        "shivverma",
        "SteveQuirk_",
        "stephguildnyc",
        "drao",
        "DanGallagherDC",
        "TBsVersion",
        "cctdaniel",
        "GarretJShaw",
        "njmacrae",
        "azakharov",
        "lokpray",
        "fern",
        "noxa_fi",
        "bankrbot",
        "flapdotsh",
        "pumpfun",
        "apedotstore",
        "ggdotxyz",
    )
    editorial_accounts: tuple[str, ...] = (
        "CoinMarketCap",
        "WhiteHouse",
        "BloombergTV",
        "Breaking911",
        "Forbes",
        "whaleinsider",
        "cakalnews",
        "Variety",
        "sherwood_news",
    )
    bankr_bot_accounts: tuple[str, ...] = (
        "bankrbot",
    )
    bankr_queries: tuple[str, ...] = (
        "@bankrbot",
    )
    discovery_queries: tuple[str, ...] = (
        '("this cat" OR "new cat" OR "cat named" OR "cat called") filter:media -filter:retweets',
        '(cat OR kitten OR kitty OR feline OR meow OR neko OR dog OR puppy OR doge OR frog OR monkey OR bird OR penguin) (meme OR mascot OR lore OR viral OR named OR called) filter:media -filter:retweets',
        '("reaction video meme" OR "reaction image meme" OR "meme template" OR "stan twitter") filter:media -filter:retweets lang:en',
    )
    x_stream_discovery_queries: tuple[str, ...] = (
        '((cat OR kitten OR kitty OR feline OR meow OR dog OR puppy OR doge OR frog OR monkey OR bird OR penguin) (meme OR viral OR reaction OR named OR called OR mascot OR lore)) has:media lang:en -is:retweet -is:reply',
        '((meme OR memeable) (named OR called OR mascot OR character OR reaction OR template)) has:media lang:en -is:retweet -is:reply',
        '("reaction video meme" OR "reaction image meme" OR "meme template" OR "stan twitter") has:media lang:en -is:retweet -is:reply',
    )
    ecosystem_discovery_queries: tuple[str, ...] = (
        '((Robinhood OR "Robinhood Chain" OR Flap OR PVE OR Noxa) (meme OR mascot OR lore OR named OR called OR cat OR dog OR frog OR reaction)) has:media lang:en -is:retweet',
    )
    trend_countries: tuple[str, ...] = (
        "United States",
    )
    rules: DetectionRules = field(default_factory=DetectionRules)
    heat: HeatRules = field(default_factory=HeatRules)

    @property
    def tikhub_api_key(self) -> str:
        return os.getenv("TIKHUB_API_KEY", "").strip()

    @property
    def x_bearer_token(self) -> str:
        return os.getenv("X_BEARER_TOKEN", "").strip()

    @property
    def robinhood_wss_url(self) -> str:
        return os.getenv("ROBINHOOD_WSS_URL", "").strip()

    @property
    def robinhood_http_url(self) -> str:
        explicit = os.getenv("ROBINHOOD_HTTP_URL", "").strip()
        if explicit:
            return explicit
        wss = self.robinhood_wss_url
        if wss.lower().startswith("wss://"):
            return "https://" + wss.split("://", 1)[1]
        if wss.lower().startswith("ws://"):
            return "http://" + wss.split("://", 1)[1]
        return ""

    @property
    def wallet_keystore_password(self) -> str:
        return os.getenv("LAUNCH_KEYSTORE_PASSWORD", "").strip()

    @property
    def wallet_transit_address(self) -> str:
        return os.getenv("WALLET_TRANSIT_ADDRESS", "").strip()

    @property
    def wallet_transit_keyfile(self) -> str:
        return os.getenv("HOTSPOT_TRANSIT_KEYFILE", "").strip()

    @property
    def wallet_sweep_configured(self) -> bool:
        return bool(self.wallet_transit_address)

    @property
    def wallet_rotation_configured(self) -> bool:
        return bool(
            self.wallet_transit_address
            and self.wallet_transit_keyfile
            and self.wallet_keystore_password
        )

    @property
    def publish_mode(self) -> str:
        value = os.getenv("HOTSPOT_PUBLISH_MODE", "dry_run").strip().lower()
        return "portal" if value == "portal" else "dry_run"

    @property
    def live_publish_confirmed(self) -> bool:
        return os.getenv("HOTSPOT_LIVE_CONFIRMATION", "").strip() == (
            "LIVE_FLAP_TOKEN_LAUNCH_IS_IRREVERSIBLE"
        )

    @property
    def live_publisher_configured(self) -> bool:
        return all(
            (
                self.publish_mode == "portal",
                self.live_publish_confirmed,
                bool(self.robinhood_wss_url or self.robinhood_http_url),
                bool(self.wallet_keystore_password),
                Path(self.wallet_registry_path).is_file(),
            )
        )

    def public_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["tikhub_configured"] = bool(self.tikhub_api_key)
        value["x_stream_configured"] = bool(self.x_bearer_token)
        value["robinhood_wss_configured"] = bool(self.robinhood_wss_url)
        value["robinhood_http_configured"] = bool(self.robinhood_http_url)
        value["robinhood_rpc_transport"] = (
            "wss"
            if self.robinhood_wss_url
            else ("http" if self.robinhood_http_url else "unconfigured")
        )
        value["publish_mode"] = self.publish_mode
        value["live_confirmation_configured"] = self.live_publish_confirmed
        value["live_publisher_configured"] = self.live_publisher_configured
        value["wallet_sweep_configured"] = self.wallet_sweep_configured
        value["wallet_rotation_configured"] = self.wallet_rotation_configured
        value["wallet_transit_address"] = self.wallet_transit_address
        value["portal_copy_configured"] = bool(
            self.portal_copy_enabled
            and (
                self.robinhood_wss_url
                or self.portal_copy_blockscout_url
                or self.portal_copy_public_rpc_url
            )
        )
        value["portal_copy_primary_transport"] = (
            "wss_subscription"
            if self.robinhood_wss_url
            else (
                "blockscout_http"
                if self.portal_copy_blockscout_url
                else (
                    "public_http_poll"
                    if self.portal_copy_public_rpc_url
                    else "unconfigured"
                )
            )
        )
        return value

    def account_query(self) -> str:
        handles = dict.fromkeys(
            (
                *self.fast_accounts,
                *self.watch_accounts,
                *self.narrative_accounts,
                *self.ecosystem_accounts,
                *self.bankr_bot_accounts,
            )
        )
        sources = " OR ".join(f"from:{handle}" for handle in handles)
        return f"({sources})"

    @staticmethod
    def _account_rules(
        accounts: tuple[str, ...], channel: str, max_length: int = 450
    ) -> list[tuple[str, str]]:
        rules: list[tuple[str, str]] = []
        current: list[str] = []
        for account in dict.fromkeys(accounts):
            candidate = [*current, f"from:{account}"]
            value = f"({' OR '.join(candidate)})"
            if current and len(value) > max_length:
                rules.append(
                    (f"({' OR '.join(current)})", f"noxa-radar:{channel}:{len(rules)}")
                )
                current = [f"from:{account}"]
            else:
                current = candidate
        if current:
            rules.append(
                (f"({' OR '.join(current)})", f"noxa-radar:{channel}:{len(rules)}")
            )
        return rules

    def x_stream_rule_specs(self) -> tuple[tuple[str, str], ...]:
        specs: list[tuple[str, str]] = []
        specs.extend(self._account_rules(self.fast_accounts, "priority_account"))
        specs.extend(self._account_rules(self.watch_accounts, "key_account"))
        specs.extend(
            self._account_rules(self.narrative_accounts, "narrative_scout")
        )
        specs.extend(self._account_rules(self.ecosystem_accounts, "ecosystem"))
        specs.extend(
            self._account_rules(self.bankr_bot_accounts, "bankr_reply")
        )
        specs.extend(
            (query, f"noxa-radar:bankr_command:{index}")
            for index, query in enumerate(self.bankr_queries)
        )
        specs.extend(
            (query, f"noxa-radar:meme_discovery:{index}")
            for index, query in enumerate(self.x_stream_discovery_queries)
        )
        specs.extend(
            (query, f"noxa-radar:ecosystem_discovery:{index}")
            for index, query in enumerate(self.ecosystem_discovery_queries)
        )
        return tuple(specs)

    def x_stream_rules(self) -> tuple[str, ...]:
        return tuple(value for value, _ in self.x_stream_rule_specs())

    def account_channels(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for channel, accounts in (
            ("ecosystem", self.ecosystem_accounts),
            ("key_account", self.watch_accounts),
            ("narrative_scout", self.narrative_accounts),
            ("priority_account", self.fast_accounts),
            ("bankr_reply", self.bankr_bot_accounts),
        ):
            for account in accounts:
                result[account.lower()] = channel
        return result


def _tuple_strings(value: Any, fallback: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(value, list):
        return fallback
    return tuple(str(item).strip() for item in value if str(item).strip())


def load_hotspot_settings(path: str | Path | None = None) -> HotspotSettings:
    config_path = Path(path or os.getenv("HOTSPOT_CONFIG", "hotspot_config.json"))
    raw: dict[str, Any] = {}
    if config_path.exists():
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("hotspot config must be a JSON object")

    base = HotspotSettings()
    rule_raw = raw.pop("rules", {})
    rule_values = asdict(base.rules)
    if isinstance(rule_raw, dict):
        rule_values.update(
            {key: value for key, value in rule_raw.items() if key in rule_values}
        )
    rules = DetectionRules(**rule_values)
    heat_raw = raw.pop("heat", {})
    heat_values = asdict(base.heat)
    if isinstance(heat_raw, dict):
        heat_values.update(
            {key: value for key, value in heat_raw.items() if key in heat_values}
        )
    heat = HeatRules(**heat_values)

    scalar_names = {
        "interval_seconds",
        "account_poll_seconds",
        "discovery_poll_seconds",
        "trend_interval_seconds",
        "request_timeout_seconds",
        "database_path",
        "wallet_registry_path",
        "tikhub_api_base",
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
        "funding_estimated_gas_units",
        "funding_refresh_seconds",
        "wallet_group_size",
        "wallet_launch_limit",
        "wallet_balance_public_rpc_url",
        "wallet_balance_refresh_seconds",
        "wallet_group_target_total_wei",
        "queue_max_age_seconds",
        "portal_copy_enabled",
        "portal_copy_blockscout_url",
        "portal_copy_public_rpc_url",
        "portal_copy_poll_seconds",
        "portal_copy_max_age_seconds",
        "portal_copy_max_backfill_blocks",
    }
    values = {
        name: raw[name]
        for name in scalar_names
        if name in raw
    }
    values["fast_accounts"] = _tuple_strings(
        raw.get("fast_accounts"), base.fast_accounts
    )
    values["watch_accounts"] = _tuple_strings(
        raw.get("watch_accounts"), base.watch_accounts
    )
    values["narrative_accounts"] = _tuple_strings(
        raw.get("narrative_accounts"), base.narrative_accounts
    )
    values["ecosystem_accounts"] = _tuple_strings(
        raw.get("ecosystem_accounts"), base.ecosystem_accounts
    )
    values["always_three_accounts"] = _tuple_strings(
        raw.get("always_three_accounts"), base.always_three_accounts
    )
    values["editorial_accounts"] = _tuple_strings(
        raw.get("editorial_accounts"), base.editorial_accounts
    )
    values["bankr_bot_accounts"] = _tuple_strings(
        raw.get("bankr_bot_accounts"), base.bankr_bot_accounts
    )
    values["bankr_queries"] = _tuple_strings(
        raw.get("bankr_queries"), base.bankr_queries
    )
    values["discovery_queries"] = _tuple_strings(
        raw.get("discovery_queries"), base.discovery_queries
    )
    values["x_stream_discovery_queries"] = _tuple_strings(
        raw.get("x_stream_discovery_queries"), base.x_stream_discovery_queries
    )
    values["ecosystem_discovery_queries"] = _tuple_strings(
        raw.get("ecosystem_discovery_queries"),
        base.ecosystem_discovery_queries,
    )
    values["trend_countries"] = _tuple_strings(
        raw.get("trend_countries"), base.trend_countries
    )
    environment_overrides = {
        "database_path": os.getenv("HOTSPOT_DATABASE_PATH", "").strip(),
        "wallet_registry_path": os.getenv("HOTSPOT_WALLET_REGISTRY", "").strip(),
        "flap_portal_address": os.getenv("FLAP_PORTAL_ADDRESS", "").strip(),
        "flap_tax_token_v3_impl": os.getenv(
            "FLAP_TAX_TOKEN_V3_IMPL", ""
        ).strip(),
        "portal_copy_public_rpc_url": os.getenv(
            "PORTAL_COPY_RPC_URL", ""
        ).strip(),
        "portal_copy_blockscout_url": os.getenv(
            "PORTAL_COPY_BLOCKSCOUT_URL", ""
        ).strip(),
    }
    values.update(
        {
            key: value
            for key, value in environment_overrides.items()
            if value
        }
    )
    return HotspotSettings(
        **{**asdict(base), **values, "rules": rules, "heat": heat}
    )
