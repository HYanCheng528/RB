from __future__ import annotations

import json
import math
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
from .pons_copy import PONS_FACTORY_ADDRESS


ROBINHOOD_NATIVE_SYMBOL = "ETH"
ROBINHOOD_PUBLIC_RPC_HTTP_URL = "https://rpc.mainnet.chain.robinhood.com"
ROBINHOOD_SEQUENCER_SUBMIT_URL = "https://sequencer.mainnet.chain.robinhood.com"
ROBINHOOD_SEQUENCER_FEED_WS_URL = "wss://feed.mainnet.chain.robinhood.com"
ROBINHOOD_EXPLORER_URL = "https://robinhoodchain.blockscout.com"
ROBINHOOD_WETH_ADDRESS = "0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73"
ROBINHOOD_USDG_ADDRESS = "0x5fc5360D0400a0Fd4f2af552ADD042D716F1d168"

UNISWAP_V2_FACTORY_ADDRESS = "0x8bceaa40b9acdfaedf85adf4ff01f5ad6517937f"
UNISWAP_V2_ROUTER02_ADDRESS = "0x89e5db8b5aa49aa85ac63f691524311aeb649eba"
UNISWAP_V3_FACTORY_ADDRESS = "0x1f7d7550b1b028f7571e69a784071f0205fd2efa"
UNISWAP_V3_QUOTER_V2_ADDRESS = "0x33e885ed0ec9bf04ecfb19341582aadcb4c8a9e7"
UNISWAP_V3_SWAP_ROUTER02_ADDRESS = "0xcaf681a66d020601342297493863e78c959e5cb2"
UNISWAP_V4_POOL_MANAGER_ADDRESS = "0x8366a39cc670b4001a1121b8f6a443a643e40951"
UNISWAP_V4_QUOTER_ADDRESS = "0x8dc178efb8111bb0973dd9d722ebeff267c98f94"
UNISWAP_V4_STATE_VIEW_ADDRESS = "0xf3334192d15450cdd385c8b70e03f9a6bd9e673b"
UNISWAP_V4_NATIVE_CURRENCY_ADDRESS = "0x0000000000000000000000000000000000000000"
UNISWAP_UNIVERSAL_ROUTER_2_1_1_ADDRESS = (
    "0x8876789976decbfcbbbe364623c63652db8c0904"
)
UNISWAP_PERMIT2_ADDRESS = "0x000000000022D473030F116dDEE9F6B43aC78BA3"

NOXA_FACTORY_ADDRESS = "0xDd84fDdEA1206115B37dbBC0ba5721530E1bA9C5"
NOXA_DISABLED_FACTORY_ADDRESS = "0xD9eC2db5f3D1b236843925949fe5bd8a3836FCcB"
NOXA_FACTORY_DEPLOYER_ADDRESS = "0x63CD726Ccc6560F571861BbAb925f9AF4a6095B2"
NOXA_API_URL = "https://api.noxa.fi/api/tokens"
NOXA_LAUNCH_API_BASE = "https://api.noxa.fi/api"
NOXA_LAUNCH_FEE_WEI = 500_000_000_000_000

SNIPER_LIVE_CONFIRMATION_PHRASE = "LIVE_SNIPER_USDG_BUY_IS_IRREVERSIBLE"
SNIPER_GENERIC_LIVE_CONFIRMATION_PHRASE = "LIVE_SNIPER_BUY_IS_IRREVERSIBLE"
NFT_MINT_LIVE_CONFIRMATION_PHRASE = "LIVE_ROUNS_MINT_IS_IRREVERSIBLE"


def _http_url_from_rpc_url(value: str) -> str:
    value = str(value or "").strip()
    if value.lower().startswith("wss://"):
        return "https://" + value.split("://", 1)[1]
    if value.lower().startswith("ws://"):
        return "http://" + value.split("://", 1)[1]
    return value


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
    twitterapi_io_api_base: str = "https://api.twitterapi.io"
    twitterapi_io_wss_url: str = (
        "wss://ws.twitterapi.io/twitter/tweet/websocket"
    )
    twitterapi_io_rule_interval_seconds: float = 1.0
    twitterapi_io_backfill_seconds: int = 120
    flap_upload_api: str = FLAP_UPLOAD_API
    flap_portal_address: str = FLAP_PORTAL_ADDRESS
    flap_tax_token_v3_impl: str = FLAP_TAX_TOKEN_V3_IMPL
    noxa_launch_api_base: str = NOXA_LAUNCH_API_BASE
    noxa_launch_factory_address: str = NOXA_FACTORY_ADDRESS
    noxa_launch_fee_wei: int = NOXA_LAUNCH_FEE_WEI
    noxa_initial_buy_wei: int = 0
    noxa_launch_config_id: int = 0
    noxa_launch_dex_id: int = 0
    noxa_funding_estimated_gas_units: int = 16_000_000
    noxa_vanity_max_iterations: int = 3_000_000
    robinhood_chain_id: int = ROBINHOOD_CHAIN_ID
    robinhood_native_symbol: str = ROBINHOOD_NATIVE_SYMBOL
    robinhood_public_rpc_http_url: str = ROBINHOOD_PUBLIC_RPC_HTTP_URL
    robinhood_explorer_url: str = ROBINHOOD_EXPLORER_URL
    sniper_submit_url: str = ROBINHOOD_SEQUENCER_SUBMIT_URL
    sniper_feed_ws_url: str = ROBINHOOD_SEQUENCER_FEED_WS_URL
    sniper_weth_address: str = ROBINHOOD_WETH_ADDRESS
    # The generic field takes precedence when configured. The legacy USDG field
    # remains the fallback so existing deployments and config files keep working.
    sniper_profile_name: str = "robinhood-mainnet-v4"
    sniper_quote_token_address: str = ""
    sniper_usdg_address: str = ROBINHOOD_USDG_ADDRESS
    sniper_quote_token_symbol: str = "USDG"
    sniper_quote_token_decimals: int = 6
    sniper_route_protocols: tuple[str, ...] = ("v4",)
    sniper_signal_sources: tuple[str, ...] = ("manual", "x")
    sniper_uniswap_v2_factory_address: str = UNISWAP_V2_FACTORY_ADDRESS
    sniper_uniswap_v2_router02_address: str = UNISWAP_V2_ROUTER02_ADDRESS
    sniper_uniswap_v3_factory_address: str = UNISWAP_V3_FACTORY_ADDRESS
    sniper_uniswap_v3_quoter_v2_address: str = UNISWAP_V3_QUOTER_V2_ADDRESS
    sniper_uniswap_v3_swap_router02_address: str = (
        UNISWAP_V3_SWAP_ROUTER02_ADDRESS
    )
    sniper_uniswap_v4_pool_manager_address: str = UNISWAP_V4_POOL_MANAGER_ADDRESS
    sniper_uniswap_v4_quoter_address: str = UNISWAP_V4_QUOTER_ADDRESS
    sniper_uniswap_v4_state_view_address: str = UNISWAP_V4_STATE_VIEW_ADDRESS
    sniper_uniswap_v4_native_currency_address: str = (
        UNISWAP_V4_NATIVE_CURRENCY_ADDRESS
    )
    sniper_universal_router_address: str = UNISWAP_UNIVERSAL_ROUTER_2_1_1_ADDRESS
    sniper_permit2_address: str = UNISWAP_PERMIT2_ADDRESS
    sniper_wallet_slot: str = "wallet-01"
    sniper_amount_in_wei: int = 0
    sniper_min_amount_out_wei: int = 1
    sniper_session_spend_limit_wei: int = 0
    # V2 names use raw ERC-20 units. They intentionally do not inherit the old
    # WETH/wei values, so a prior configuration cannot become a huge USDG order.
    sniper_amount_in_raw: int = 0
    sniper_min_amount_out_raw: int = 1
    sniper_session_spend_limit_raw: int = 0
    sniper_rpc_min_interval_seconds: float = 0.10
    sniper_route_wait_seconds: float = 15.0
    sniper_v4_backfill_blocks: int = 5_000
    sniper_noxa_factory_address: str = NOXA_FACTORY_ADDRESS
    sniper_noxa_factory_deployer_address: str = NOXA_FACTORY_DEPLOYER_ADDRESS
    sniper_noxa_api_url: str = NOXA_API_URL
    sniper_noxa_api_poll_seconds: float = 2.0
    sniper_noxa_v3_fee: int = 10_000
    sniper_gas_limit: int = 800_000
    sniper_approval_gas_limit: int = 120_000
    sniper_nonce_refresh_seconds: int = 15
    sniper_transaction_deadline_seconds: int = 60
    sniper_permit_expiration_seconds: int = 3_600
    initial_quote_wei: int = 1_000_000_000_000
    launch_tax_rate_bps: int = 1_000
    receipt_timeout_seconds: int = 90
    gas_limit_multiplier_bps: int = 12_000
    gas_price_multiplier_bps: int = 10_100
    funding_gas_price_multiplier_bps: int = 20_000
    funding_estimated_gas_units: int = 2_000_000
    funding_refresh_seconds: int = 30
    wallet_group_size: int = 10
    wallet_standby_create_at: int = 40
    wallet_launch_limit: int = 50
    wallet_force_rotate_seconds: int = 5 * 60 * 60
    wallet_balance_public_rpc_url: str = ROBINHOOD_PUBLIC_RPC_HTTP_URL
    wallet_balance_refresh_seconds: int = 60
    wallet_group_target_total_wei: int = 60_000_000_000_000_000
    queue_max_age_seconds: int = 300
    publisher_workers: int = 3
    portal_copy_enabled: bool = False
    portal_copy_blockscout_url: str = ROBINHOOD_EXPLORER_URL
    portal_copy_public_rpc_url: str = ROBINHOOD_PUBLIC_RPC_HTTP_URL
    portal_copy_poll_seconds: float = 1.0
    portal_copy_max_age_seconds: int = 120
    portal_copy_max_backfill_blocks: int = 600
    pons_copy_enabled: bool = False
    pons_factory_address: str = PONS_FACTORY_ADDRESS
    pons_api_base: str = "https://www.ponsfamily.com"
    pons_copy_poll_seconds: float = 1.0
    pons_copy_max_age_seconds: int = 30
    pons_initial_buy_threshold_wei: int = 500_000_000_000_000_000
    pons_trusted_deployers: tuple[str, ...] = ()
    # Upcoming-token discovery is intentionally independent from the launch
    # automation master switch. The dataclass default stays off for embedded
    # and test users; production enables it explicitly in hotspot_config.json.
    launch_radar_enabled: bool = False
    launch_radar_poll_seconds: int = 30
    launch_radar_retention_hours: int = 24 * 14
    launch_radar_official_accounts: tuple[str, ...] = (
        "Lennart_up",
        "mmdotgg",
        "NoxaLaunchpad",
        "noxa_fi",
        "the_hood_father",
        "RobinhoodApp",
        "RobinhoodCrypto",
        "RobinhoodComms",
        "flapdotsh",
        "pumpfun",
        "apedotstore",
        "ggdotxyz",
        "Uniswap",
    )
    # Industry figures are a separate launch-radar source. This list is
    # deliberately curated and must never be derived from fast/watch/sniper
    # accounts, which serve different automation workflows.
    launch_radar_important_accounts: tuple[str, ...] = (
        "cz_binance",
        "heyibinance",
        "VitalikButerin",
        "vladtenev",
        "brian_armstrong",
        "jessepollak",
        "haydenzadams",
        "StaniKulechov",
        "sandeepnailwal",
        "toly",
        "rajgokal",
        "el33th4xor",
        "sgoldfed",
        "SergeyNazarov",
        "sreeramkannan",
        "paoloardoino",
        "jerallaire",
        "justinsuntron",
        "RuneKek",
        "AndreCronjeTech",
        "ethereumJoseph",
        "chameleon_jeff",
        "AntonioMJuliano",
        "kaiynne",
    )
    launch_radar_third_party_accounts: tuple[str, ...] = (
        "TrenchToday01",
        "gmgnapp001",
        "gmgnai",
        "CoinMarketCap",
        "bullishrunhood",
        "seahood",
        "MemeCompanyRH",
        "whaleinsider",
        "cakalnews",
        "sherwood_news",
        "haze0x",
        "THETRENCHERYA",
    )
    launch_radar_x_queries: tuple[str, ...] = (
        '(("token launch" OR "launching our token" OR '
        '"token generation event" OR TGE OR "fair launch") '
        "(token OR coin OR crypto)) "
        "lang:en -is:retweet",
        '(("launch date" OR "launches on" OR "goes live" OR '
        '"trading starts" OR "claim opens") '
        "(token OR coin OR airdrop)) "
        "lang:en -is:retweet",
        '(("Robinhood Chain" OR Robinhood OR Noxa) '
        '("token launch" OR TGE OR "launching soon" OR '
        '"launch date")) -is:retweet',
    )
    launch_radar_tikhub_queries: tuple[str, ...] = (
        '(("token launch" OR "launching our token" OR '
        '"token generation event" OR TGE OR "fair launch") '
        "(token OR coin OR crypto)) "
        "lang:en -filter:retweets",
        '(("launch date" OR "launches on" OR "goes live" OR '
        '"trading starts" OR "claim opens") '
        "(token OR coin OR airdrop)) "
        "lang:en -filter:retweets",
        '(("Robinhood Chain" OR Robinhood OR Noxa) '
        '("token launch" OR TGE OR "launching soon" OR '
        '"launch date")) -filter:retweets',
    )
    sniper_accounts: tuple[str, ...] = (
        "Lennart_up",
        "mmdotgg",
    )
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
    meme_accounts: tuple[str, ...] = (
        "PRguitarman",
        "idrawcooksfbs",
        "quantisthememe",
        "NeverhoodMeme",
        "MemeCompanyRH",
        "cateclub",
        "bingusdevss",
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
    twitterapi_io_bankr_queries: tuple[str, ...] = (
        "@bankrbot filter:media -from:bankrbot",
        "from:bankrbot 0x",
    )
    discovery_queries: tuple[str, ...] = (
        '(cat OR kitten OR kitty OR feline OR meow OR neko OR dog OR puppy OR doge OR frog OR monkey OR bird OR penguin) (meme OR mascot OR lore OR viral OR named OR called) filter:media -filter:retweets',
        '("this cat" OR "new cat" OR "cat named" OR "cat called") filter:media -filter:retweets lang:en',
        '((meme OR memeable) (named OR called OR mascot OR character OR reaction OR template)) filter:media lang:en -filter:retweets -filter:replies',
    )
    x_stream_discovery_queries: tuple[str, ...] = (
        '((cat OR kitten OR kitty OR feline OR meow OR dog OR puppy OR doge OR frog OR monkey OR bird OR penguin) (meme OR viral OR reaction OR named OR called OR mascot OR lore)) has:media lang:en -is:retweet -is:reply',
        '("this cat" OR "new cat" OR "cat named" OR "cat called") has:media lang:en -is:retweet -is:reply',
        '((meme OR memeable) (named OR called OR mascot OR character OR reaction OR template)) has:media lang:en -is:retweet -is:reply',
    )
    x_stream_discovery_rule_names: tuple[str, ...] = (
        "animal_media",
        "animal_cat_media",
        "explicit_meme",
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
    def launch_radar_pushplus_token(self) -> str:
        return os.getenv("LAUNCH_RADAR_PUSHPLUS_TOKEN", "").strip()

    @property
    def x_bearer_token(self) -> str:
        return os.getenv("X_BEARER_TOKEN", "").strip()

    @property
    def twitterapi_io_api_key(self) -> str:
        return os.getenv("TWITTERAPI_IO_KEY", "").strip()

    @property
    def sniper_read_rpc_url(self) -> str:
        return (
            os.getenv("SNIPER_READ_RPC_URL", "").strip()
            or self.robinhood_http_url
            or self.robinhood_wss_url
            or self.robinhood_public_rpc_http_url
        )

    @property
    def sniper_live_confirmed(self) -> bool:
        return os.getenv("SNIPER_LIVE_CONFIRMATION", "").strip() in {
            SNIPER_GENERIC_LIVE_CONFIRMATION_PHRASE,
            SNIPER_LIVE_CONFIRMATION_PHRASE,
        }

    @property
    def sniper_live_configured(self) -> bool:
        return all(
            (
                self.sniper_live_confirmed,
                bool(self.sniper_read_rpc_url),
                bool(self.sniper_submit_url),
                bool(self.sniper_wallet_slot),
                self.sniper_amount_in_raw > 0,
                self.sniper_min_amount_out_raw >= 1,
                self.sniper_session_spend_limit_raw >= self.sniper_amount_in_raw,
                bool(self.wallet_keystore_password),
                Path(self.wallet_registry_path).is_file(),
            )
        )

    @property
    def nft_mint_live_confirmed(self) -> bool:
        return os.getenv("NFT_MINT_LIVE_CONFIRMATION", "").strip() == (
            NFT_MINT_LIVE_CONFIRMATION_PHRASE
        )

    @property
    def robinhood_wss_url(self) -> str:
        return os.getenv("ROBINHOOD_WSS_URL", "").strip()

    @property
    def robinhood_http_url(self) -> str:
        explicit = os.getenv("ROBINHOOD_HTTP_URL", "").strip()
        if explicit:
            return explicit
        return _http_url_from_rpc_url(self.robinhood_wss_url)

    @property
    def nft_mint_primary_rpc_url(self) -> str:
        """Prefer the paid dRPC transport specifically for NFT mint reads."""
        explicit = os.getenv("NFT_MINT_PRIMARY_RPC_URL", "").strip()
        return _http_url_from_rpc_url(
            explicit
            or self.robinhood_wss_url
            or self.robinhood_http_url
            or self.robinhood_public_rpc_http_url
        )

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
        value["twitterapi_io_configured"] = bool(
            self.twitterapi_io_api_key
        )
        value["launch_radar_configured"] = bool(
            self.launch_radar_enabled
            and (
                self.x_bearer_token
                or self.twitterapi_io_api_key
                or self.tikhub_api_key
            )
        )
        value["sniper_read_rpc_configured"] = bool(self.sniper_read_rpc_url)
        value["sniper_live_confirmation_configured"] = self.sniper_live_confirmed
        value["sniper_live_configured"] = self.sniper_live_configured
        value["nft_mint_live_confirmation_configured"] = (
            self.nft_mint_live_confirmed
        )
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
        value["pons_copy_configured"] = bool(
            self.pons_copy_enabled
            and self.pons_factory_address
            and (self.robinhood_wss_url or self.pons_api_base)
        )
        value["pons_copy_primary_transport"] = (
            "wss_subscription" if self.robinhood_wss_url else "pons_api_poll"
        )
        return value

    def account_query(self) -> str:
        launch_accounts: tuple[str, ...] = ()
        if self.launch_radar_enabled:
            launch_accounts = (
                *self.launch_radar_official_accounts,
                *self.launch_radar_third_party_accounts,
                *self.launch_radar_important_accounts,
            )
        handles = dict.fromkeys(
            (
                *self.fast_accounts,
                *self.watch_accounts,
                *self.narrative_accounts,
                *self.meme_accounts,
                *self.ecosystem_accounts,
                *self.bankr_bot_accounts,
                *self.sniper_accounts,
                *launch_accounts,
            )
        )
        sources = " OR ".join(f"from:{handle}" for handle in handles)
        return f"({sources})"

    def launch_radar_account_query(self) -> str:
        accounts = dict.fromkeys(
            (
                *self.launch_radar_official_accounts,
                *self.launch_radar_third_party_accounts,
                *self.launch_radar_important_accounts,
            )
        )
        sources = " OR ".join(f"from:{handle}" for handle in accounts)
        return f"({sources})" if sources else ""

    def launch_radar_tikhub_search_queries(self) -> tuple[str, ...]:
        if not self.launch_radar_enabled:
            return ()
        return tuple(
            dict.fromkeys(
                value
                for value in (
                    self.launch_radar_account_query(),
                    *self.launch_radar_tikhub_queries,
                )
                if value
            )
        )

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
        use_twitterapi_io = bool(self.twitterapi_io_api_key)
        bankr_accounts = {
            account.lower() for account in self.bankr_bot_accounts
        }

        def official_accounts(accounts: tuple[str, ...]) -> tuple[str, ...]:
            if not use_twitterapi_io:
                return accounts
            return tuple(
                account
                for account in accounts
                if account.lower() not in bankr_accounts
            )

        specs.extend(
            self._account_rules(self.sniper_accounts, "sniper_account")
        )
        if self.launch_radar_enabled:
            specs.extend(
                self._account_rules(
                    self.launch_radar_official_accounts,
                    "launch_radar_official",
                )
            )
            specs.extend(
                self._account_rules(
                    self.launch_radar_third_party_accounts,
                    "launch_radar_third_party",
                )
            )
            specs.extend(
                self._account_rules(
                    self.launch_radar_important_accounts,
                    "launch_radar_important",
                )
            )
            specs.extend(
                (query, f"noxa-radar:launch_radar_query:{index}")
                for index, query in enumerate(self.launch_radar_x_queries)
            )
        meme_accounts = {account.lower() for account in self.meme_accounts}
        narrative_accounts = tuple(
            account
            for account in self.narrative_accounts
            if account.lower() not in meme_accounts
        )
        specs.extend(
            self._account_rules(
                official_accounts(self.fast_accounts), "priority_account"
            )
        )
        specs.extend(
            self._account_rules(
                official_accounts(self.watch_accounts), "key_account"
            )
        )
        specs.extend(
            self._account_rules(
                official_accounts(narrative_accounts), "narrative_scout"
            )
        )
        specs.extend(
            self._account_rules(
                official_accounts(self.meme_accounts), "meme_account"
            )
        )
        specs.extend(
            self._account_rules(
                official_accounts(self.ecosystem_accounts), "ecosystem"
            )
        )
        if use_twitterapi_io:
            return tuple(specs)
        specs.extend(
            self._account_rules(self.bankr_bot_accounts, "bankr_reply")
        )
        specs.extend(
            (query, f"noxa-radar:bankr_command:{index}")
            for index, query in enumerate(self.bankr_queries)
        )
        specs.extend(
            (
                query,
                "noxa-radar:meme_discovery:"
                + (
                    self.x_stream_discovery_rule_names[index]
                    if index < len(self.x_stream_discovery_rule_names)
                    else str(index)
                ),
            )
            for index, query in enumerate(self.x_stream_discovery_queries)
        )
        specs.extend(
            (query, f"noxa-radar:ecosystem_discovery:{index}")
            for index, query in enumerate(self.ecosystem_discovery_queries)
        )
        return tuple(specs)

    @staticmethod
    def _twitterapi_io_query(value: str) -> str:
        return (
            value.replace("has:media", "filter:media")
            .replace("-is:retweet", "-filter:retweets")
            .replace("-is:reply", "-filter:replies")
        )

    def twitterapi_io_rule_specs(self) -> tuple[tuple[str, str], ...]:
        if not self.twitterapi_io_api_key:
            return ()
        specs: list[tuple[str, str]] = []
        specs.extend(
            self._account_rules(
                self.sniper_accounts,
                "sniper_account",
                max_length=240,
            )
        )
        if self.launch_radar_enabled:
            specs.extend(
                self._account_rules(
                    self.launch_radar_official_accounts,
                    "launch_radar_official",
                    max_length=240,
                )
            )
            specs.extend(
                self._account_rules(
                    self.launch_radar_third_party_accounts,
                    "launch_radar_third_party",
                    max_length=240,
                )
            )
            specs.extend(
                self._account_rules(
                    self.launch_radar_important_accounts,
                    "launch_radar_important",
                    max_length=240,
                )
            )
            specs.extend(
                (
                    self._twitterapi_io_query(query),
                    f"noxa-radar:launch_radar_query:{index}",
                )
                for index, query in enumerate(self.launch_radar_x_queries)
            )
        specs.extend(
            (
                query,
                "noxa-radar:bankr_"
                + ("command" if index == 0 else "reply")
                + f":{index}",
            )
            for index, query in enumerate(self.twitterapi_io_bankr_queries)
        )
        specs.extend(
            (
                query,
                "noxa-radar:meme_discovery:"
                + (
                    self.x_stream_discovery_rule_names[index]
                    if index < len(self.x_stream_discovery_rule_names)
                    else str(index)
                ),
            )
            for index, query in enumerate(self.discovery_queries)
        )
        specs.extend(
            (
                self._twitterapi_io_query(query),
                f"noxa-radar:ecosystem_discovery:{index}",
            )
            for index, query in enumerate(self.ecosystem_discovery_queries)
        )
        unique: list[tuple[str, str]] = []
        for value, tag in specs:
            value = value.strip()
            if not value or (value, tag) in unique:
                continue
            if len(value) > 255:
                raise ValueError(
                    f"TwitterAPI.io rule exceeds 255 characters: {tag}"
                )
            unique.append((value, tag))
        return tuple(unique)

    def x_stream_rules(self) -> tuple[str, ...]:
        return tuple(value for value, _ in self.x_stream_rule_specs())

    def account_channels(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for channel, accounts in (
            (
                "launch_radar_official",
                (
                    self.launch_radar_official_accounts
                    if self.launch_radar_enabled
                    else ()
                ),
            ),
            (
                "launch_radar_third_party",
                (
                    self.launch_radar_third_party_accounts
                    if self.launch_radar_enabled
                    else ()
                ),
            ),
            (
                "launch_radar_important",
                (
                    self.launch_radar_important_accounts
                    if self.launch_radar_enabled
                    else ()
                ),
            ),
            ("ecosystem", self.ecosystem_accounts),
            ("key_account", self.watch_accounts),
            ("narrative_scout", self.narrative_accounts),
            ("meme_account", self.meme_accounts),
            ("priority_account", self.fast_accounts),
            ("bankr_reply", self.bankr_bot_accounts),
            ("sniper_account", self.sniper_accounts),
        ):
            for account in accounts:
                result[account.lower()] = channel
        return result


def _tuple_strings(value: Any, fallback: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(value, list):
        return fallback
    return tuple(str(item).strip() for item in value if str(item).strip())


def _environment_integer(name: str, *, minimum: int) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        value = int(raw, 10)
    except ValueError as exc:
        raise ValueError(f"{name} must be a base-10 integer") from exc
    if not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def _environment_float(name: str, *, minimum: float) -> float | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def _environment_boolean(name: str) -> bool | None:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return None
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false")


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
        "twitterapi_io_api_base",
        "twitterapi_io_wss_url",
        "twitterapi_io_rule_interval_seconds",
        "twitterapi_io_backfill_seconds",
        "flap_upload_api",
        "flap_portal_address",
        "flap_tax_token_v3_impl",
        "noxa_launch_api_base",
        "noxa_launch_factory_address",
        "noxa_launch_fee_wei",
        "noxa_initial_buy_wei",
        "noxa_launch_config_id",
        "noxa_launch_dex_id",
        "noxa_funding_estimated_gas_units",
        "noxa_vanity_max_iterations",
        "robinhood_chain_id",
        "robinhood_native_symbol",
        "robinhood_public_rpc_http_url",
        "robinhood_explorer_url",
        "sniper_submit_url",
        "sniper_feed_ws_url",
        "sniper_weth_address",
        "sniper_profile_name",
        "sniper_quote_token_address",
        "sniper_usdg_address",
        "sniper_quote_token_symbol",
        "sniper_quote_token_decimals",
        "sniper_uniswap_v2_factory_address",
        "sniper_uniswap_v2_router02_address",
        "sniper_uniswap_v3_factory_address",
        "sniper_uniswap_v3_quoter_v2_address",
        "sniper_uniswap_v3_swap_router02_address",
        "sniper_uniswap_v4_pool_manager_address",
        "sniper_uniswap_v4_quoter_address",
        "sniper_uniswap_v4_state_view_address",
        "sniper_uniswap_v4_native_currency_address",
        "sniper_universal_router_address",
        "sniper_permit2_address",
        "sniper_wallet_slot",
        "sniper_amount_in_wei",
        "sniper_min_amount_out_wei",
        "sniper_session_spend_limit_wei",
        "sniper_amount_in_raw",
        "sniper_min_amount_out_raw",
        "sniper_session_spend_limit_raw",
        "sniper_rpc_min_interval_seconds",
        "sniper_route_wait_seconds",
        "sniper_v4_backfill_blocks",
        "sniper_noxa_factory_address",
        "sniper_noxa_factory_deployer_address",
        "sniper_noxa_api_url",
        "sniper_noxa_api_poll_seconds",
        "sniper_noxa_v3_fee",
        "sniper_gas_limit",
        "sniper_approval_gas_limit",
        "sniper_nonce_refresh_seconds",
        "sniper_transaction_deadline_seconds",
        "sniper_permit_expiration_seconds",
        "initial_quote_wei",
        "launch_tax_rate_bps",
        "receipt_timeout_seconds",
        "gas_limit_multiplier_bps",
        "gas_price_multiplier_bps",
        "funding_gas_price_multiplier_bps",
        "funding_estimated_gas_units",
        "funding_refresh_seconds",
        "wallet_group_size",
        "wallet_standby_create_at",
        "wallet_launch_limit",
        "wallet_force_rotate_seconds",
        "wallet_balance_public_rpc_url",
        "wallet_balance_refresh_seconds",
        "wallet_group_target_total_wei",
        "queue_max_age_seconds",
        "publisher_workers",
        "portal_copy_enabled",
        "portal_copy_blockscout_url",
        "portal_copy_public_rpc_url",
        "portal_copy_poll_seconds",
        "portal_copy_max_age_seconds",
        "portal_copy_max_backfill_blocks",
        "pons_copy_enabled",
        "pons_factory_address",
        "pons_api_base",
        "pons_copy_poll_seconds",
        "pons_copy_max_age_seconds",
        "pons_initial_buy_threshold_wei",
        "launch_radar_enabled",
        "launch_radar_poll_seconds",
        "launch_radar_retention_hours",
    }
    values = {
        name: raw[name]
        for name in scalar_names
        if name in raw
    }
    values["sniper_accounts"] = _tuple_strings(
        raw.get("sniper_accounts"), base.sniper_accounts
    )
    values["launch_radar_official_accounts"] = _tuple_strings(
        raw.get("launch_radar_official_accounts"),
        base.launch_radar_official_accounts,
    )
    values["launch_radar_third_party_accounts"] = _tuple_strings(
        raw.get("launch_radar_third_party_accounts"),
        base.launch_radar_third_party_accounts,
    )
    values["launch_radar_important_accounts"] = _tuple_strings(
        raw.get("launch_radar_important_accounts"),
        base.launch_radar_important_accounts,
    )
    values["launch_radar_x_queries"] = _tuple_strings(
        raw.get("launch_radar_x_queries"),
        base.launch_radar_x_queries,
    )
    values["launch_radar_tikhub_queries"] = _tuple_strings(
        raw.get("launch_radar_tikhub_queries"),
        base.launch_radar_tikhub_queries,
    )
    values["sniper_route_protocols"] = _tuple_strings(
        raw.get("sniper_route_protocols"), base.sniper_route_protocols
    )
    values["sniper_signal_sources"] = _tuple_strings(
        raw.get("sniper_signal_sources"), base.sniper_signal_sources
    )
    values["fast_accounts"] = _tuple_strings(
        raw.get("fast_accounts"), base.fast_accounts
    )
    values["watch_accounts"] = _tuple_strings(
        raw.get("watch_accounts"), base.watch_accounts
    )
    values["narrative_accounts"] = _tuple_strings(
        raw.get("narrative_accounts"), base.narrative_accounts
    )
    values["meme_accounts"] = _tuple_strings(
        raw.get("meme_accounts"), base.meme_accounts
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
    values["twitterapi_io_bankr_queries"] = _tuple_strings(
        raw.get("twitterapi_io_bankr_queries"),
        base.twitterapi_io_bankr_queries,
    )
    values["discovery_queries"] = _tuple_strings(
        raw.get("discovery_queries"), base.discovery_queries
    )
    values["x_stream_discovery_queries"] = _tuple_strings(
        raw.get("x_stream_discovery_queries"), base.x_stream_discovery_queries
    )
    values["x_stream_discovery_rule_names"] = _tuple_strings(
        raw.get("x_stream_discovery_rule_names"),
        base.x_stream_discovery_rule_names,
    )
    values["ecosystem_discovery_queries"] = _tuple_strings(
        raw.get("ecosystem_discovery_queries"),
        base.ecosystem_discovery_queries,
    )
    values["pons_trusted_deployers"] = _tuple_strings(
        raw.get("pons_trusted_deployers"),
        base.pons_trusted_deployers,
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
        "noxa_launch_api_base": os.getenv(
            "NOXA_LAUNCH_API_BASE", ""
        ).strip(),
        "noxa_launch_factory_address": os.getenv(
            "NOXA_LAUNCH_FACTORY_ADDRESS", ""
        ).strip(),
        "portal_copy_public_rpc_url": os.getenv(
            "PORTAL_COPY_RPC_URL", ""
        ).strip(),
        "portal_copy_blockscout_url": os.getenv(
            "PORTAL_COPY_BLOCKSCOUT_URL", ""
        ).strip(),
        "sniper_wallet_slot": os.getenv("SNIPER_WALLET_SLOT", "").strip(),
        "sniper_submit_url": os.getenv("SNIPER_SUBMIT_URL", "").strip(),
        "sniper_feed_ws_url": os.getenv("SNIPER_FEED_WS_URL", "").strip(),
        "sniper_weth_address": os.getenv("SNIPER_WETH_ADDRESS", "").strip(),
        "sniper_profile_name": os.getenv("SNIPER_PROFILE_NAME", "").strip(),
        "sniper_quote_token_address": os.getenv(
            "SNIPER_QUOTE_TOKEN_ADDRESS", ""
        ).strip(),
        "sniper_quote_token_symbol": os.getenv(
            "SNIPER_QUOTE_TOKEN_SYMBOL", ""
        ).strip(),
        "sniper_usdg_address": os.getenv("SNIPER_USDG_ADDRESS", "").strip(),
        "sniper_uniswap_v2_factory_address": os.getenv(
            "SNIPER_UNISWAP_V2_FACTORY_ADDRESS", ""
        ).strip(),
        "sniper_uniswap_v2_router02_address": os.getenv(
            "SNIPER_UNISWAP_V2_ROUTER02_ADDRESS", ""
        ).strip(),
        "sniper_uniswap_v3_factory_address": os.getenv(
            "SNIPER_UNISWAP_V3_FACTORY_ADDRESS", ""
        ).strip(),
        "sniper_uniswap_v3_quoter_v2_address": os.getenv(
            "SNIPER_UNISWAP_V3_QUOTER_V2_ADDRESS", ""
        ).strip(),
        "sniper_uniswap_v3_swap_router02_address": os.getenv(
            "SNIPER_UNISWAP_V3_SWAP_ROUTER02_ADDRESS", ""
        ).strip(),
        "sniper_uniswap_v4_pool_manager_address": os.getenv(
            "SNIPER_UNISWAP_V4_POOL_MANAGER_ADDRESS", ""
        ).strip(),
        "sniper_uniswap_v4_quoter_address": os.getenv(
            "SNIPER_UNISWAP_V4_QUOTER_ADDRESS", ""
        ).strip(),
        "sniper_uniswap_v4_state_view_address": os.getenv(
            "SNIPER_UNISWAP_V4_STATE_VIEW_ADDRESS", ""
        ).strip(),
        "sniper_uniswap_v4_native_currency_address": os.getenv(
            "SNIPER_UNISWAP_V4_NATIVE_CURRENCY_ADDRESS", ""
        ).strip(),
        "sniper_universal_router_address": os.getenv(
            "SNIPER_UNIVERSAL_ROUTER_ADDRESS", ""
        ).strip(),
        "sniper_permit2_address": os.getenv(
            "SNIPER_PERMIT2_ADDRESS", ""
        ).strip(),
        "sniper_noxa_factory_address": os.getenv(
            "SNIPER_NOXA_FACTORY_ADDRESS", ""
        ).strip(),
        "sniper_noxa_factory_deployer_address": os.getenv(
            "SNIPER_NOXA_FACTORY_DEPLOYER_ADDRESS", ""
        ).strip(),
        "sniper_noxa_api_url": os.getenv("SNIPER_NOXA_API_URL", "").strip(),
    }
    values.update(
        {
            key: value
            for key, value in environment_overrides.items()
            if value
        }
    )
    account_override = os.getenv("SNIPER_X_ACCOUNTS", "").strip()
    if account_override:
        values["sniper_accounts"] = tuple(
            account.strip().lstrip("@")
            for account in account_override.split(",")
            if account.strip().lstrip("@")
        )
    for field_name, environment_name in (
        ("launch_radar_official_accounts", "LAUNCH_RADAR_OFFICIAL_ACCOUNTS"),
        (
            "launch_radar_third_party_accounts",
            "LAUNCH_RADAR_THIRD_PARTY_ACCOUNTS",
        ),
        (
            "launch_radar_important_accounts",
            "LAUNCH_RADAR_IMPORTANT_ACCOUNTS",
        ),
    ):
        override = os.getenv(environment_name, "").strip()
        if override:
            values[field_name] = tuple(
                account.strip().lstrip("@")
                for account in override.split(",")
                if account.strip().lstrip("@")
            )
    launch_radar_enabled = _environment_boolean("LAUNCH_RADAR_ENABLED")
    if launch_radar_enabled is not None:
        values["launch_radar_enabled"] = launch_radar_enabled
    for field_name, environment_name in (
        ("sniper_route_protocols", "SNIPER_ROUTE_PROTOCOLS"),
        ("sniper_signal_sources", "SNIPER_SIGNAL_SOURCES"),
    ):
        override = os.getenv(environment_name, "").strip()
        if override:
            values[field_name] = tuple(
                item.strip().lower()
                for item in override.split(",")
                if item.strip()
            )
    for field_name, environment_name, minimum in (
        ("sniper_amount_in_wei", "SNIPER_AMOUNT_IN_WEI", 0),
        ("sniper_min_amount_out_wei", "SNIPER_MIN_AMOUNT_OUT_WEI", 1),
        (
            "sniper_session_spend_limit_wei",
            "SNIPER_SESSION_SPEND_LIMIT_WEI",
            0,
        ),
    ):
        environment_value = _environment_integer(
            environment_name,
            minimum=minimum,
        )
        if environment_value is not None:
            values[field_name] = environment_value
    for field_name, environment_name, minimum in (
        ("sniper_amount_in_raw", "SNIPER_AMOUNT_IN_RAW", 0),
        ("sniper_min_amount_out_raw", "SNIPER_MIN_AMOUNT_OUT_RAW", 1),
        (
            "sniper_session_spend_limit_raw",
            "SNIPER_SESSION_SPEND_LIMIT_RAW",
            0,
        ),
    ):
        environment_value = _environment_integer(
            environment_name,
            minimum=minimum,
        )
        if environment_value is not None:
            values[field_name] = environment_value
    for field_name, environment_name, minimum in (
        ("sniper_quote_token_decimals", "SNIPER_QUOTE_TOKEN_DECIMALS", 0),
        ("sniper_v4_backfill_blocks", "SNIPER_V4_BACKFILL_BLOCKS", 1),
        ("noxa_launch_fee_wei", "NOXA_LAUNCH_FEE_WEI", 0),
        ("noxa_initial_buy_wei", "NOXA_INITIAL_BUY_WEI", 0),
        ("noxa_launch_config_id", "NOXA_LAUNCH_CONFIG_ID", 0),
        ("noxa_launch_dex_id", "NOXA_LAUNCH_DEX_ID", 0),
        (
            "noxa_funding_estimated_gas_units",
            "NOXA_FUNDING_ESTIMATED_GAS_UNITS",
            21_000,
        ),
        (
            "noxa_vanity_max_iterations",
            "NOXA_VANITY_MAX_ITERATIONS",
            1,
        ),
        ("sniper_noxa_v3_fee", "SNIPER_NOXA_V3_FEE", 1),
        ("sniper_gas_limit", "SNIPER_GAS_LIMIT", 21_000),
        ("sniper_approval_gas_limit", "SNIPER_APPROVAL_GAS_LIMIT", 21_000),
        ("sniper_nonce_refresh_seconds", "SNIPER_NONCE_REFRESH_SECONDS", 0),
        (
            "sniper_transaction_deadline_seconds",
            "SNIPER_TRANSACTION_DEADLINE_SECONDS",
            1,
        ),
        (
            "sniper_permit_expiration_seconds",
            "SNIPER_PERMIT_EXPIRATION_SECONDS",
            1,
        ),
        ("launch_radar_poll_seconds", "LAUNCH_RADAR_POLL_SECONDS", 1),
        (
            "launch_radar_retention_hours",
            "LAUNCH_RADAR_RETENTION_HOURS",
            1,
        ),
    ):
        environment_value = _environment_integer(
            environment_name,
            minimum=minimum,
        )
        if environment_value is not None:
            values[field_name] = environment_value
    for field_name, environment_name in (
        ("sniper_rpc_min_interval_seconds", "SNIPER_RPC_MIN_INTERVAL_SECONDS"),
        ("sniper_route_wait_seconds", "SNIPER_ROUTE_WAIT_SECONDS"),
        ("sniper_noxa_api_poll_seconds", "SNIPER_NOXA_API_POLL_SECONDS"),
    ):
        environment_value = _environment_float(environment_name, minimum=0.0)
        if environment_value is not None:
            values[field_name] = environment_value
    return HotspotSettings(
        **{**asdict(base), **values, "rules": rules, "heat": heat}
    )
