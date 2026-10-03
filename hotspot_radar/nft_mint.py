from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from eth_account import Account
from eth_utils import is_address, keccak, to_checksum_address

from .config import ROBINHOOD_PUBLIC_RPC_HTTP_URL
from .http_rpc import HttpRpcClient, StickyRpcFailoverClient
from .wallets import WalletPool, WalletPoolError


ROUNS_CHAIN_ID = 4663
ROUNS_NFT_ADDRESS = "0xe30B6f878B92aE10577E6B2d37d64313d33fD299"
ROUNS_SEADROP_ADDRESS = "0x00005EA00Ac477B1030CE78506496e8C2dE24bf5"
ROUNS_FEE_RECIPIENT = "0x0000A26B00c1F0DF003000390027140000fAa719"
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
ROUNS_MINT_PUBLIC_SELECTOR = "0x161ac21f"
ROUNS_PRICE_WEI = 1_400_000_000_000_000
ROUNS_SALE_START = 1_784_808_000
ROUNS_SALE_END = 1_785_412_800
ROUNS_MAX_PER_WALLET = 12
ROUNS_FEE_BPS = 1_000
ROUNS_MAX_SUPPLY = 4_000
ROUNS_DEFAULT_GAS_LIMIT = 400_000
ROUNS_MIN_GAS_LIMIT = 200_000
ROUNS_MAX_GAS_LIMIT = 1_000_000
ROUNS_DEFAULT_GAS_PRICE_MULTIPLIER = 2
ROUNS_MIN_GAS_PRICE_MULTIPLIER = 1
ROUNS_MAX_GAS_PRICE_MULTIPLIER = 10
ROUNS_NFT_CODEHASH = (
    "0xe3e252831cdd0c11e1327d04a57ddd9bfa11ef49d50edb524040d98bfb228bc4"
)
ROUNS_SEADROP_CODEHASH = (
    "0x53e4b9339cf624803c9a7d0195576cca5b917920813508d86b3eb93dcbabeb5c"
)
ROUNS_ARM_CONFIRMATION = "ARM ROUNS"
NFT_MINT_PORTFOLIO_CONFIRMATION = "ARM NFTS"
NFT_MINT_MAX_WALLETS = 100

GET_PUBLIC_DROP_SELECTOR = "0x" + keccak(text="getPublicDrop(address)")[:4].hex()
GET_MINT_STATS_SELECTOR = "0x" + keccak(text="getMintStats(address)")[:4].hex()
GET_CREATOR_PAYOUT_ADDRESS_SELECTOR = (
    "0x" + keccak(text="getCreatorPayoutAddress(address)")[:4].hex()
)
GET_FEE_RECIPIENT_IS_ALLOWED_SELECTOR = (
    "0x" + keccak(text="getFeeRecipientIsAllowed(address,address)")[:4].hex()
)
MINT_SEADROP_SELECTOR = "0x" + keccak(text="mintSeaDrop(address,uint256)")[:4].hex()
ROUNS_AUTH_PROBE_ADDRESS = "0x000000000000000000000000000000000000dEaD"

_UNBROADCAST_STATUSES = frozenset(
    {"queued", "armed", "waiting", "preparing", "cancel_requested"}
)
_BROADCAST_STATUSES = frozenset(
    {"signed", "broadcasting", "broadcast_unknown", "pending"}
)
_RESERVED_STATUSES = frozenset(
    {
        "queued",
        "armed",
        "waiting",
        "preparing",
        "signed",
        "broadcasting",
        "broadcast_unknown",
        "pending",
    }
)


class NftMintError(RuntimeError):
    """Base error for the fixed-profile NFT mint engine."""


class NftMintNotReady(NftMintError):
    """Raised when a mint cannot safely be armed or executed."""


class NftMintGuardError(NftMintNotReady):
    """Raised when a fixed on-chain guard no longer matches the profile."""


@dataclass(frozen=True)
class RounsMintProfile:
    profile_id: str = "rouns"
    display_name: str = "Rouns"
    opensea_slug: str = "rounshood"
    official_url: str = "https://rounshood.com/"
    arm_confirmation: str = ROUNS_ARM_CONFIRMATION
    featured_free_mint: bool = False
    chain_id: int = ROUNS_CHAIN_ID
    nft_address: str = ROUNS_NFT_ADDRESS
    seadrop_address: str = ROUNS_SEADROP_ADDRESS
    fee_recipient: str = ROUNS_FEE_RECIPIENT
    selector: str = ROUNS_MINT_PUBLIC_SELECTOR
    price_wei: int = ROUNS_PRICE_WEI
    sale_start: int = ROUNS_SALE_START
    sale_end: int = ROUNS_SALE_END
    max_per_wallet: int = ROUNS_MAX_PER_WALLET
    fee_bps: int = ROUNS_FEE_BPS
    restrict_fee_recipients: bool = True
    max_supply: int = ROUNS_MAX_SUPPLY
    nft_codehash: str = ROUNS_NFT_CODEHASH
    seadrop_codehash: str = ROUNS_SEADROP_CODEHASH

    def public_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "display_name": self.display_name,
            "opensea_slug": self.opensea_slug,
            "official_url": self.official_url,
            "opensea_url": (
                "https://opensea.io/collection/"
                f"{self.opensea_slug}/overview"
            ),
            "arm_confirmation": self.arm_confirmation,
            "featured_free_mint": self.featured_free_mint,
            "chain_id": self.chain_id,
            "nft_address": self.nft_address,
            "seadrop_address": self.seadrop_address,
            "fee_recipient": self.fee_recipient,
            "selector": self.selector,
            "price_wei": str(self.price_wei),
            "sale_start": self.sale_start,
            "sale_end": self.sale_end,
            "max_per_wallet": self.max_per_wallet,
            "fee_bps": self.fee_bps,
            "restrict_fee_recipients": self.restrict_fee_recipients,
            "max_supply": self.max_supply,
            "nft_codehash": self.nft_codehash,
            "seadrop_codehash": self.seadrop_codehash,
        }


ROUNS_PROFILE = RounsMintProfile()

FUNKY_MATES_PROFILE = RounsMintProfile(
    profile_id="funky-mates",
    display_name="Funky Mates",
    opensea_slug="funky-mates-robinhood",
    official_url="https://funkymates.xyz/",
    arm_confirmation="ARM FUNKY",
    nft_address="0xfC8A36d1C5957465334dE700304F8d88C60B6145",
    price_wei=1_000_000_000_000_000,
    sale_start=1_784_824_200,
    sale_end=1_784_827_800,
    max_per_wallet=999,
    max_supply=999,
)

ROBINHOOD_SEALS_PROFILE = RounsMintProfile(
    profile_id="robinhood-seals",
    display_name="Robinhood Seals",
    opensea_slug="seals-robinhood",
    official_url="",
    arm_confirmation="ARM SEALS",
    nft_address="0x08f984410b8c23486bc97972b067298b38fe60dd",
    price_wei=275_000_000_000_000,
    sale_start=1_784_829_600,
    sale_end=1_784_916_000,
    max_per_wallet=5,
    max_supply=10_000,
)

HOOD_DOODS_PROFILE = RounsMintProfile(
    profile_id="hood-doods",
    display_name="Hood Doods",
    opensea_slug="hood-doods-robinhood",
    official_url="https://hooddoods.xyz/",
    arm_confirmation="ARM HOOD",
    featured_free_mint=True,
    nft_address="0x4d92f36EfA8D20383412225a6523f1A686E34FCA",
    price_wei=0,
    sale_start=1_784_829_659,
    sale_end=1_784_833_259,
    max_per_wallet=1,
    max_supply=2_222,
)

ROBINPOPS_PROFILE = RounsMintProfile(
    profile_id="robinpops",
    display_name="RobinPops",
    opensea_slug="robinpopseth",
    official_url="https://robinpops.xyz/",
    arm_confirmation="ARM ROBINPOPS",
    nft_address="0x93B1847e9163ad0deb646EcC6fA6FF0f1FF2e15B",
    price_wei=100_000_000_000_000,
    sale_start=1_784_831_460,
    sale_end=1_785_436_260,
    max_per_wallet=10,
    max_supply=10_000,
)

NFT_MINT_PROFILES = {
    profile.profile_id: profile
    for profile in (
        ROUNS_PROFILE,
        FUNKY_MATES_PROFILE,
        ROBINHOOD_SEALS_PROFILE,
        HOOD_DOODS_PROFILE,
        ROBINPOPS_PROFILE,
    )
}
NFT_MINT_PORTFOLIO_PROFILE_IDS = (
    "funky-mates",
    "robinhood-seals",
    "hood-doods",
    "robinpops",
)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )


def _quantity(value: Any, *, field: str = "quantity") -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an integer") from exc
    if str(value).strip() != str(result) and not isinstance(value, int):
        raise ValueError(f"{field} must be an integer")
    return result


def _hex_int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    text = str(value or "0")
    return int(text, 16) if text.lower().startswith("0x") else int(text)


def _address_word(address: str) -> bytes:
    if not is_address(address):
        raise ValueError("invalid Ethereum address")
    return bytes.fromhex(address[2:]).rjust(32, b"\x00")


def encode_mint_public(
    profile: RounsMintProfile,
    minter: str,
    quantity: int,
) -> str:
    """Encode the fixed SeaDrop public-mint payload for one allowlisted profile."""

    amount = _quantity(quantity)
    if not is_address(minter):
        raise ValueError("invalid minter address")
    if amount < 1 or amount > profile.max_per_wallet:
        raise ValueError(
            f"quantity must be between 1 and {profile.max_per_wallet}"
        )
    payload = b"".join(
        (
            bytes.fromhex(profile.selector[2:]),
            _address_word(profile.nft_address),
            _address_word(profile.fee_recipient),
            # SeaDrop interprets this argument as minterIfNotPayer.  A normal
            # self-paid mint must use address(0), otherwise the wallet may pay
            # for a different recipient.
            _address_word(ZERO_ADDRESS),
            amount.to_bytes(32, "big"),
        )
    )
    return "0x" + payload.hex()


def encode_rouns_mint_public(minter: str, quantity: int) -> str:
    """Backward-compatible encoder for the original Rouns profile."""

    return encode_mint_public(ROUNS_PROFILE, minter, quantity)


def _public_drop_call_data(profile: RounsMintProfile) -> str:
    return GET_PUBLIC_DROP_SELECTOR + _address_word(profile.nft_address).hex()


def _mint_stats_call_data(profile: RounsMintProfile, minter: str) -> str:
    return GET_MINT_STATS_SELECTOR + _address_word(minter).hex()


def _creator_payout_call_data(profile: RounsMintProfile) -> str:
    return GET_CREATOR_PAYOUT_ADDRESS_SELECTOR + _address_word(
        profile.nft_address
    ).hex()


def _fee_recipient_allowed_call_data(profile: RounsMintProfile) -> str:
    return (
        GET_FEE_RECIPIENT_IS_ALLOWED_SELECTOR
        + _address_word(profile.nft_address).hex()
        + _address_word(profile.fee_recipient).hex()
    )


def _mint_seadrop_probe_call_data() -> str:
    return (
        MINT_SEADROP_SELECTOR
        + _address_word(ROUNS_AUTH_PROBE_ADDRESS).hex()
        + (1).to_bytes(32, "big").hex()
    )


def _decode_words(value: str, minimum: int) -> list[int]:
    text = str(value or "0x")
    if not text.startswith("0x"):
        raise NftMintGuardError("contract call returned non-hex data")
    raw = bytes.fromhex(text[2:])
    if len(raw) < minimum * 32 or len(raw) % 32:
        raise NftMintGuardError("contract call returned malformed ABI data")
    return [int.from_bytes(raw[offset : offset + 32], "big") for offset in range(0, len(raw), 32)]


def _decode_bool(value: Any, *, field: str) -> bool:
    words = _decode_words(str(value), 1)
    if len(words) != 1 or words[0] not in (0, 1):
        raise NftMintGuardError(f"{field} returned malformed ABI data")
    return bool(words[0])


def _decode_address(value: Any, *, field: str) -> str:
    text = str(value or "0x")
    if not text.startswith("0x"):
        raise NftMintGuardError(f"{field} returned non-hex data")
    try:
        raw = bytes.fromhex(text[2:])
    except ValueError as exc:
        raise NftMintGuardError(f"{field} returned malformed ABI data") from exc
    if len(raw) != 32 or any(raw[:12]):
        raise NftMintGuardError(f"{field} returned malformed ABI data")
    return to_checksum_address("0x" + raw[12:].hex())


def _safe_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    allowed = (
        "transactionHash",
        "blockHash",
        "blockNumber",
        "status",
        "gasUsed",
        "effectiveGasPrice",
        "from",
        "to",
        "contractAddress",
    )
    return {name: receipt[name] for name in allowed if name in receipt}


class NftMintEngine:
    """Fixed Rouns/SeaDrop multi-wallet mint scheduler.

    The browser-facing inputs are deliberately limited to wallet slots, a
    per-wallet quantity and a bounded gas limit. Contract, selector, recipient,
    value and sale guards are constants, so this class cannot be repurposed as
    an arbitrary signer.
    """

    def __init__(
        self,
        settings: Any,
        store: Any,
        wallet_pool: WalletPool,
        wallet_lock: Callable[[str], threading.Lock],
        *,
        profile: RounsMintProfile = ROUNS_PROFILE,
        rpc: Any | None = None,
        rpc_factory: Callable[[], Any] | None = None,
        owns_rpc: bool | None = None,
        sequencer: Any | None = None,
        sequencer_factory: Callable[[], Any] | None = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.store = store
        self.wallet_pool = wallet_pool
        self._wallet_lock_provider = wallet_lock
        self.profile = profile
        self._rpc = rpc
        self._rpc_factory = rpc_factory
        self._owns_rpc = rpc is None if owns_rpc is None else bool(owns_rpc)
        self._injected_sequencer = sequencer
        self._sequencers: dict[str, Any] = {}
        self._sequencer_factory = sequencer_factory
        self._owns_sequencer = sequencer is None
        self._now = now

        self._state = threading.Condition(threading.RLock())
        self._armed = False
        self._closed = False
        self._generation = 0
        self._active_executions = 0
        self._campaign_id = ""
        self._plan_digest = ""
        self._plan: dict[str, Any] | None = None
        self._plans: dict[str, dict[str, Any]] = {}
        self._cancel_event: threading.Event | None = None
        self._coordinator: threading.Thread | None = None
        self._workers: set[threading.Thread] = set()
        self._monitors: set[threading.Thread] = set()
        self._retry_claims: set[tuple[int, str]] = set()
        self._last_error = ""
        self._last_event = ""
        self._recover_inflight_orders()

    @property
    def armed(self) -> bool:
        with self._state:
            return self._armed

    # -- JSON-RPC adapters -------------------------------------------------

    def _configured_primary_rpc_url(self) -> str:
        value = str(
            getattr(self.settings, "nft_mint_primary_rpc_url", "")
            or getattr(self.settings, "nft_mint_rpc_url", "")
            or getattr(self.settings, "robinhood_http_url", "")
            or getattr(self.settings, "sniper_read_rpc_url", "")
        ).strip()
        if value.lower().startswith("wss://"):
            return "https://" + value.split("://", 1)[1]
        if value.lower().startswith("ws://"):
            return "http://" + value.split("://", 1)[1]
        return value

    def _ensure_rpc(self) -> Any:
        with self._state:
            if self._rpc is not None:
                return self._rpc
            if self._closed:
                raise NftMintNotReady("NFT mint engine is closed")
            if self._rpc_factory is not None:
                self._rpc = self._rpc_factory()
                return self._rpc
            primary_url = self._configured_primary_rpc_url()
            if not primary_url:
                raise NftMintNotReady("NFT mint RPC URL is not configured")
            public_url = ROBINHOOD_PUBLIC_RPC_HTTP_URL
            primary_timeout = max(
                0.1,
                float(
                    getattr(
                        self.settings,
                        "nft_mint_primary_rpc_timeout_seconds",
                        0.75,
                    )
                ),
            )
            public_timeout = max(
                0.1,
                float(
                    getattr(
                        self.settings,
                        "nft_mint_public_rpc_timeout_seconds",
                        1.5,
                    )
                ),
            )
            if primary_url.rstrip("/") == public_url.rstrip("/"):
                self._rpc = HttpRpcClient(
                    public_url,
                    timeout=public_timeout,
                    retries=0,
                )
            else:
                self._rpc = StickyRpcFailoverClient(
                    HttpRpcClient(
                        primary_url,
                        timeout=primary_timeout,
                        retries=0,
                    ),
                    HttpRpcClient(
                        public_url,
                        timeout=public_timeout,
                        retries=0,
                    ),
                )
            return self._rpc

    def _rpc_route_status(self) -> dict[str, Any]:
        with self._state:
            rpc = self._rpc
            owns_rpc = self._owns_rpc
        route_status = getattr(rpc, "route_status", None)
        if callable(route_status):
            value = route_status()
            return {
                "active": str(value.get("active", "drpc")),
                "failovers": max(0, int(value.get("failovers", 0))),
            }
        if rpc is not None and not owns_rpc:
            return {"active": "injected", "failovers": 0}
        primary_url = self._configured_primary_rpc_url()
        active = (
            "official_public"
            if primary_url.rstrip("/")
            == ROBINHOOD_PUBLIC_RPC_HTTP_URL.rstrip("/")
            else "drpc"
        )
        return {"active": active, "failovers": 0}

    def _rpc_call(self, method: str, params: list[Any]) -> Any:
        rpc = self._ensure_rpc()
        caller = getattr(rpc, "call", None)
        if callable(caller):
            return caller(method, params)
        if method == "eth_chainId" and callable(getattr(rpc, "chain_id", None)):
            return hex(int(rpc.chain_id()))
        if method == "eth_getCode" and callable(getattr(rpc, "code", None)):
            return rpc.code(params[0], params[1] if len(params) > 1 else "latest")
        if method == "eth_getBalance" and callable(getattr(rpc, "balance", None)):
            return hex(int(rpc.balance(params[0], params[1] if len(params) > 1 else "latest")))
        if method == "eth_getTransactionCount" and callable(
            getattr(rpc, "transaction_count", None)
        ):
            return hex(
                int(
                    rpc.transaction_count(
                        params[0], params[1] if len(params) > 1 else "pending"
                    )
                )
            )
        if method == "eth_gasPrice" and callable(getattr(rpc, "gas_price", None)):
            return hex(int(rpc.gas_price()))
        if method == "eth_getTransactionReceipt" and callable(
            getattr(rpc, "receipt", None)
        ):
            return rpc.receipt(params[0])
        if method == "eth_getTransactionByHash" and callable(
            getattr(rpc, "transaction", None)
        ):
            return rpc.transaction(params[0])
        if method == "eth_call" and callable(getattr(rpc, "eth_call", None)):
            return rpc.eth_call(params[0], params[1] if len(params) > 1 else "latest")
        raise NftMintNotReady(f"RPC adapter does not support {method}")

    def _ensure_sequencer(self, wallet_key: str) -> Any | None:
        with self._state:
            if self._injected_sequencer is not None:
                return self._injected_sequencer
            key = str(wallet_key).casefold()
            if key in self._sequencers:
                return self._sequencers[key]
            if self._closed:
                return None
            if self._sequencer_factory is not None:
                value = self._sequencer_factory()
                self._sequencers[key] = value
                return value
            url = str(getattr(self.settings, "sniper_submit_url", "") or "")
            if not url:
                return None
            # Kept local to avoid loading the much larger token-sniper module
            # for read-only previews.
            from .sniper import SequencerBroadcaster

            value = SequencerBroadcaster(
                url,
                timeout=int(getattr(self.settings, "request_timeout_seconds", 20)),
            )
            self._sequencers[key] = value
            return value

    def _redact_error(self, value: Any) -> str:
        text = str(value or "NFT mint operation failed")
        secrets = (
            str(
                getattr(self.settings, "nft_mint_primary_rpc_url", "") or ""
            ),
            str(getattr(self.settings, "nft_mint_rpc_url", "") or ""),
            str(getattr(self.settings, "robinhood_http_url", "") or ""),
            str(getattr(self.settings, "robinhood_wss_url", "") or ""),
            str(getattr(self.settings, "sniper_read_rpc_url", "") or ""),
            str(getattr(self.settings, "sniper_submit_url", "") or ""),
            str(getattr(self.settings, "wallet_keystore_password", "") or ""),
        )
        for secret in secrets:
            if secret:
                text = text.replace(secret, "[redacted]")
        return text[:500]

    def _broadcast(
        self,
        raw: bytes,
        expected_hash: str,
        wallet_key: str,
    ) -> tuple[str, str]:
        direct_error: Exception | None = None
        sequencer = self._ensure_sequencer(wallet_key)
        if sequencer is not None:
            try:
                returned = str(
                    sequencer.send_raw_transaction(raw, expected_hash)
                )
                if returned.lower() != expected_hash.lower():
                    raise NftMintError(
                        "official sequencer returned a different transaction hash"
                    )
                return returned, "official_sequencer"
            except Exception as exc:
                direct_error = exc
        try:
            returned = str(self._ensure_rpc().send_raw_transaction(raw))
            if returned.lower() != expected_hash.lower():
                raise NftMintError("read RPC returned a different transaction hash")
            return returned, "read_rpc_fallback"
        except Exception as fallback_error:
            if direct_error is None:
                raise NftMintError(
                    "transaction broadcast failed through the configured RPC"
                ) from fallback_error
            raise NftMintError(
                "official sequencer and fallback RPC both failed"
            ) from fallback_error

    def _code_hash(self, address: str) -> str:
        rpc = self._ensure_rpc()
        direct = getattr(rpc, "code_hash", None)
        if callable(direct):
            value = str(direct(address)).lower()
            return value if value.startswith("0x") else "0x" + value
        code = str(self._rpc_call("eth_getCode", [address, "latest"]) or "0x")
        return self._runtime_code_hash(code, address)

    @staticmethod
    def _runtime_code_hash(code: Any, address: str) -> str:
        code = str(code or "0x")
        if not code.startswith("0x") or len(code) <= 2:
            raise NftMintGuardError(f"no runtime code at {address}")
        try:
            raw = bytes.fromhex(code[2:])
        except ValueError as exc:
            raise NftMintGuardError("RPC returned malformed runtime code") from exc
        return "0x" + keccak(raw).hex()

    def _public_drop(self) -> dict[str, Any]:
        rpc = self._ensure_rpc()
        direct = getattr(rpc, "public_drop", None)
        if callable(direct):
            value = direct(self.profile.nft_address)
        else:
            value = self._rpc_call(
                "eth_call",
                [
                    {
                        "to": self.profile.seadrop_address,
                        "data": _public_drop_call_data(self.profile),
                    },
                    "latest",
                ],
            )
        return self._decode_public_drop(value)

    @staticmethod
    def _decode_public_drop(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return {
                "mint_price": _hex_int(
                    value.get("mint_price", value.get("mintPrice", 0))
                ),
                "start_time": _hex_int(
                    value.get("start_time", value.get("startTime", 0))
                ),
                "end_time": _hex_int(value.get("end_time", value.get("endTime", 0))),
                "max_per_wallet": _hex_int(
                    value.get(
                        "max_per_wallet",
                        value.get("maxTotalMintableByWallet", 0),
                    )
                ),
                "fee_bps": _hex_int(value.get("fee_bps", value.get("feeBps", 0))),
                "restrict_fee_recipients": bool(
                    value.get(
                        "restrict_fee_recipients",
                        value.get("restrictFeeRecipients", False),
                    )
                ),
            }
        if isinstance(value, (tuple, list)):
            words = [_hex_int(item) for item in value]
        else:
            words = _decode_words(str(value), 6)
        return {
            "mint_price": words[0],
            "start_time": words[1],
            "end_time": words[2],
            "max_per_wallet": words[3],
            "fee_bps": words[4],
            "restrict_fee_recipients": bool(words[5]),
        }

    def _fee_recipient_allowed(self) -> bool:
        rpc = self._ensure_rpc()
        direct = getattr(rpc, "fee_recipient_is_allowed", None)
        if callable(direct):
            return bool(
                direct(
                    self.profile.nft_address,
                    self.profile.fee_recipient,
                )
            )
        value = self._rpc_call(
            "eth_call",
            [
                {
                    "to": self.profile.seadrop_address,
                    "data": _fee_recipient_allowed_call_data(self.profile),
                },
                "latest",
            ],
        )
        return _decode_bool(value, field="getFeeRecipientIsAllowed")

    def _creator_payout_address(self) -> str:
        rpc = self._ensure_rpc()
        direct = getattr(rpc, "creator_payout_address", None)
        if callable(direct):
            value = str(direct(self.profile.nft_address))
            if not is_address(value):
                raise NftMintGuardError(
                    "getCreatorPayoutAddress returned an invalid address"
                )
            return to_checksum_address(value)
        value = self._rpc_call(
            "eth_call",
            [
                {
                    "to": self.profile.seadrop_address,
                    "data": _creator_payout_call_data(self.profile),
                },
                "latest",
            ],
        )
        return _decode_address(value, field="getCreatorPayoutAddress")

    def _seadrop_mint_authorized(self) -> bool:
        rpc = self._ensure_rpc()
        direct = getattr(rpc, "seadrop_mint_authorized", None)
        if callable(direct):
            return bool(
                direct(
                    self.profile.nft_address,
                    self.profile.seadrop_address,
                )
            )
        try:
            value = self._rpc_call(
                "eth_call",
                [
                    {
                        "from": self.profile.seadrop_address,
                        "to": self.profile.nft_address,
                        "data": _mint_seadrop_probe_call_data(),
                        "gas": hex(self._gas_limit()),
                    },
                    "latest",
                ],
            )
        except Exception as exc:
            raise NftMintGuardError(
                "SeaDrop-to-NFT mint authorization probe failed"
            ) from exc
        if str(value or "0x") != "0x":
            raise NftMintGuardError(
                "SeaDrop-to-NFT mint authorization probe returned data"
            )
        return True

    def _authorization_snapshot(self) -> dict[str, Any]:
        fee_recipient_allowed = self._fee_recipient_allowed()
        creator_payout_address = self._creator_payout_address()
        seadrop_mint_authorized = self._seadrop_mint_authorized()
        if not fee_recipient_allowed:
            raise NftMintGuardError(
                "configured SeaDrop fee recipient is no longer allowed"
            )
        if creator_payout_address.lower() == ZERO_ADDRESS.lower():
            raise NftMintGuardError("SeaDrop creator payout address is zero")
        if not seadrop_mint_authorized:
            raise NftMintGuardError("NFT no longer authorizes the configured SeaDrop")
        return {
            "seadrop_mint_authorized": True,
            "fee_recipient_allowed": True,
            "creator_payout_address": creator_payout_address,
        }

    def _mint_stats(self, address: str) -> dict[str, int]:
        rpc = self._ensure_rpc()
        direct = getattr(rpc, "mint_stats", None)
        if callable(direct):
            value = direct(address)
        else:
            value = self._rpc_call(
                "eth_call",
                [
                    {
                        "to": self.profile.nft_address,
                        "data": _mint_stats_call_data(self.profile, address),
                    },
                    "latest",
                ],
            )
        return self._decode_mint_stats(value)

    @staticmethod
    def _decode_mint_stats(value: Any) -> dict[str, int]:
        if isinstance(value, dict):
            return {
                "minted": _hex_int(
                    value.get("minted", value.get("minter_num_minted", 0))
                ),
                "total_supply": _hex_int(value.get("total_supply", 0)),
                "max_supply": _hex_int(value.get("max_supply", 0)),
            }
        if isinstance(value, (tuple, list)):
            words = [_hex_int(item) for item in value]
        else:
            words = _decode_words(str(value), 3)
        if len(words) < 3:
            raise NftMintGuardError("getMintStats returned incomplete data")
        return {
            "minted": words[0],
            "total_supply": words[1],
            "max_supply": words[2],
        }

    # -- Fixed guards and plans -------------------------------------------

    def _guard_snapshot(self) -> dict[str, Any]:
        rpc = self._ensure_rpc()
        batch_call = getattr(rpc, "batch_call", None)
        if callable(batch_call):
            try:
                (
                    chain_value,
                    nft_code,
                    seadrop_code,
                    public_drop_value,
                    fee_recipient_value,
                    creator_payout_value,
                    mint_probe_value,
                ) = batch_call(
                    [
                        ("eth_chainId", []),
                        (
                            "eth_getCode",
                            [self.profile.nft_address, "latest"],
                        ),
                        (
                            "eth_getCode",
                            [self.profile.seadrop_address, "latest"],
                        ),
                        (
                            "eth_call",
                            [
                                {
                                    "to": self.profile.seadrop_address,
                                    "data": _public_drop_call_data(self.profile),
                                },
                                "latest",
                            ],
                        ),
                        (
                            "eth_call",
                            [
                                {
                                    "to": self.profile.seadrop_address,
                                    "data": _fee_recipient_allowed_call_data(
                                        self.profile
                                    ),
                                },
                                "latest",
                            ],
                        ),
                        (
                            "eth_call",
                            [
                                {
                                    "to": self.profile.seadrop_address,
                                    "data": _creator_payout_call_data(self.profile),
                                },
                                "latest",
                            ],
                        ),
                        (
                            "eth_call",
                            [
                                {
                                    "from": self.profile.seadrop_address,
                                    "to": self.profile.nft_address,
                                    "data": _mint_seadrop_probe_call_data(),
                                    "gas": hex(self._gas_limit()),
                                },
                                "latest",
                            ],
                        ),
                    ]
                )
            except NftMintGuardError:
                raise
            except Exception as exc:
                raise NftMintGuardError(
                    "batched on-chain mint guard failed"
                ) from exc
            chain_id = _hex_int(chain_value)
            nft_codehash = self._runtime_code_hash(
                nft_code,
                self.profile.nft_address,
            )
            seadrop_codehash = self._runtime_code_hash(
                seadrop_code,
                self.profile.seadrop_address,
            )
            public_drop = self._decode_public_drop(public_drop_value)
            authorization = {
                "fee_recipient_allowed": _decode_bool(
                    fee_recipient_value,
                    field="getFeeRecipientIsAllowed",
                ),
                "creator_payout_address": _decode_address(
                    creator_payout_value,
                    field="getCreatorPayoutAddress",
                ),
                "seadrop_mint_authorized": str(mint_probe_value or "0x") == "0x",
            }
            if str(mint_probe_value or "0x") != "0x":
                raise NftMintGuardError(
                    "SeaDrop-to-NFT mint authorization probe returned data"
                )
        else:
            chain_id = _hex_int(self._rpc_call("eth_chainId", []))
            nft_codehash = self._code_hash(self.profile.nft_address)
            seadrop_codehash = self._code_hash(self.profile.seadrop_address)
            public_drop = self._public_drop()
            authorization = self._authorization_snapshot()
        if chain_id != self.profile.chain_id:
            raise NftMintGuardError(
                f"wrong chain: expected {self.profile.chain_id}, got {chain_id}"
            )
        if nft_codehash.lower() != self.profile.nft_codehash.lower():
            raise NftMintGuardError(
                f"{self.profile.display_name} NFT runtime codehash mismatch"
            )
        if seadrop_codehash.lower() != self.profile.seadrop_codehash.lower():
            raise NftMintGuardError("SeaDrop runtime codehash mismatch")
        expected = {
            "mint_price": self.profile.price_wei,
            "start_time": self.profile.sale_start,
            "end_time": self.profile.sale_end,
            "max_per_wallet": self.profile.max_per_wallet,
            "fee_bps": self.profile.fee_bps,
            "restrict_fee_recipients": self.profile.restrict_fee_recipients,
        }
        mismatches = [
            name
            for name, expected_value in expected.items()
            if (
                bool(public_drop.get(name))
                if isinstance(expected_value, bool)
                else int(public_drop.get(name, -1))
            )
            != expected_value
        ]
        if mismatches:
            raise NftMintGuardError(
                "SeaDrop public drop config mismatch: " + ", ".join(mismatches)
            )
        if not bool(authorization.get("seadrop_mint_authorized")):
            raise NftMintGuardError("NFT no longer authorizes the configured SeaDrop")
        if not bool(authorization.get("fee_recipient_allowed")):
            raise NftMintGuardError(
                "configured SeaDrop fee recipient is no longer allowed"
            )
        if (
            str(authorization.get("creator_payout_address", "")).lower()
            == ZERO_ADDRESS.lower()
        ):
            raise NftMintGuardError("SeaDrop creator payout address is zero")
        return {
            "chain_id": chain_id,
            "nft_codehash": nft_codehash.lower(),
            "seadrop_codehash": seadrop_codehash.lower(),
            "public_drop": public_drop,
            "authorization": authorization,
        }

    def _wallets(self, wallet_slots: Iterable[str]) -> list[dict[str, Any]]:
        if isinstance(wallet_slots, (str, bytes)):
            raise ValueError("wallet_slots must be a list")
        slots = [str(slot).strip() for slot in wallet_slots]
        if not slots:
            raise ValueError("select at least one wallet")
        if len(slots) > NFT_MINT_MAX_WALLETS:
            raise ValueError(
                f"at most {NFT_MINT_MAX_WALLETS} wallets may be selected"
            )
        if any(not slot for slot in slots):
            raise ValueError("wallet slot cannot be empty")
        folded = [slot.casefold() for slot in slots]
        if len(set(folded)) != len(folded):
            raise ValueError("wallet slots must be unique")
        result: list[dict[str, Any]] = []
        seen_addresses: set[str] = set()
        for slot in slots:
            try:
                wallet = dict(self.wallet_pool.wallet(slot))
            except (WalletPoolError, KeyError) as exc:
                raise ValueError(f"unknown wallet slot: {slot}") from exc
            if not bool(wallet.get("enabled", True)):
                raise ValueError(f"wallet is disabled: {slot}")
            address = str(wallet.get("address", ""))
            if not is_address(address):
                raise ValueError(f"wallet has an invalid address: {slot}")
            address_key = address.lower()
            if address_key in seen_addresses:
                raise ValueError("selected slots contain the same wallet address")
            seen_addresses.add(address_key)
            result.append(
                {
                    "slot": slot,
                    "address": to_checksum_address(address),
                }
            )
        return result

    def _existing_commitments(self) -> dict[str, dict[str, int]]:
        commitments: dict[str, dict[str, int]] = {}
        for order in self.store.nft_mint_orders(limit=1000):
            metadata = order.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            collection = str(
                metadata.get("nft_address", order.get("nft_address", ""))
            ).lower()
            if collection and collection != self.profile.nft_address.lower():
                continue
            address = str(order.get("wallet_address", "")).lower()
            if not address:
                continue
            quantity = max(0, _hex_int(order.get("quantity", 0)))
            bucket = commitments.setdefault(address, {"reserved": 0, "confirmed": 0})
            status = str(order.get("status", "")).lower()
            if status in _RESERVED_STATUSES:
                bucket["reserved"] += quantity
            elif status == "confirmed":
                bucket["confirmed"] += quantity
        return commitments

    def _wallet_read_snapshots(
        self,
        wallets: Iterable[dict[str, Any]],
    ) -> dict[str, dict[str, Any]] | None:
        """Batch wallet stats and balances to keep all-wallet previews light."""

        rpc = self._ensure_rpc()
        batch_call = getattr(rpc, "batch_call", None)
        if not callable(batch_call):
            return None
        items = [dict(wallet) for wallet in wallets]
        snapshots: dict[str, dict[str, Any]] = {}
        # Forty calls per request stays comfortably below common RPC batch
        # limits while reducing a 60-wallet preview to three HTTP round trips.
        for offset in range(0, len(items), 20):
            chunk = items[offset : offset + 20]
            calls: list[tuple[str, list[Any]]] = []
            for wallet in chunk:
                address = str(wallet["address"])
                calls.extend(
                    [
                        (
                            "eth_call",
                            [
                                {
                                    "to": self.profile.nft_address,
                                    "data": _mint_stats_call_data(
                                        self.profile,
                                        address,
                                    ),
                                },
                                "pending",
                            ],
                        ),
                        ("eth_getBalance", [address, "pending"]),
                    ]
                )
            try:
                values = batch_call(calls)
            except Exception as exc:
                raise NftMintNotReady(
                    "wallet preview RPC batch failed"
                ) from exc
            if len(values) != len(calls):
                raise NftMintNotReady(
                    "wallet preview RPC batch returned incomplete data"
                )
            for index, wallet in enumerate(chunk):
                stats_value = values[index * 2]
                balance_value = values[index * 2 + 1]
                snapshots[str(wallet["address"]).lower()] = {
                    "stats": self._decode_mint_stats(stats_value),
                    "balance": _hex_int(balance_value),
                }
        return snapshots

    def _gas_limit(self, requested: Any | None = None) -> int:
        raw = (
            getattr(
                self.settings,
                "nft_mint_gas_limit",
                ROUNS_DEFAULT_GAS_LIMIT,
            )
            if requested is None
            else requested
        )
        if isinstance(raw, bool):
            raise ValueError("gas_limit must be an integer")
        try:
            value = int(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("gas_limit must be an integer") from exc
        if isinstance(raw, float) and not raw.is_integer():
            raise ValueError("gas_limit must be an integer")
        if isinstance(raw, str) and str(value) != raw.strip():
            raise ValueError("gas_limit must be an integer")
        if value < ROUNS_MIN_GAS_LIMIT or value > ROUNS_MAX_GAS_LIMIT:
            raise ValueError(
                "gas_limit must be between "
                f"{ROUNS_MIN_GAS_LIMIT} and {ROUNS_MAX_GAS_LIMIT}"
            )
        return value

    def _gas_price_multiplier(self, requested: Any | None = None) -> int:
        raw = (
            getattr(
                self.settings,
                "nft_mint_gas_price_multiplier",
                ROUNS_DEFAULT_GAS_PRICE_MULTIPLIER,
            )
            if requested is None
            else requested
        )
        if isinstance(raw, bool):
            raise ValueError("gas_price_multiplier must be an integer")
        try:
            value = int(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("gas_price_multiplier must be an integer") from exc
        if isinstance(raw, float) and not raw.is_integer():
            raise ValueError("gas_price_multiplier must be an integer")
        if isinstance(raw, str) and str(value) != raw.strip():
            raise ValueError("gas_price_multiplier must be an integer")
        if (
            value < ROUNS_MIN_GAS_PRICE_MULTIPLIER
            or value > ROUNS_MAX_GAS_PRICE_MULTIPLIER
        ):
            raise ValueError(
                "gas_price_multiplier must be between "
                f"{ROUNS_MIN_GAS_PRICE_MULTIPLIER} and "
                f"{ROUNS_MAX_GAS_PRICE_MULTIPLIER}"
            )
        return value

    def _fee_fields(
        self,
        gas_price: int,
        multiplier: Any | None = None,
    ) -> dict[str, int]:
        resolved_multiplier = self._gas_price_multiplier(multiplier)
        max_fee = max(1, int(gas_price) * resolved_multiplier)
        hard_cap = int(
            getattr(self.settings, "nft_mint_max_fee_per_gas_wei", 0) or 0
        )
        if hard_cap > 0 and max_fee > hard_cap:
            raise NftMintNotReady(
                f"gas price exceeds configured NFT mint cap: {max_fee} > {hard_cap}"
            )
        priority = max(
            0,
            int(
                getattr(
                    self.settings,
                    "nft_mint_max_priority_fee_per_gas_wei",
                    0,
                )
            ),
        )
        if priority > max_fee:
            raise NftMintNotReady("NFT mint priority fee exceeds max fee")
        return {
            "type": 2,
            "maxFeePerGas": max_fee,
            "maxPriorityFeePerGas": priority,
        }

    def preview(
        self,
        wallet_slots: Iterable[str],
        quantity: int,
        gas_limit: Any | None = None,
        gas_price_multiplier: Any | None = None,
    ) -> dict[str, Any]:
        """Build a read-only plan. No keyfile is opened and nothing is signed."""

        amount = _quantity(quantity)
        if amount < 1 or amount > self.profile.max_per_wallet:
            raise ValueError(
                f"quantity must be between 1 and {self.profile.max_per_wallet}"
            )
        wallets = self._wallets(wallet_slots)
        guard = self._guard_snapshot()
        now = int(self._now())
        if now >= self.profile.sale_end:
            raise NftMintNotReady(
                f"{self.profile.display_name} public sale has ended"
            )
        gas_price = _hex_int(self._rpc_call("eth_gasPrice", []))
        multiplier = self._gas_price_multiplier(gas_price_multiplier)
        fee_fields = self._fee_fields(gas_price, multiplier)
        gas_limit = self._gas_limit(gas_limit)
        commitments = self._existing_commitments()
        wallet_snapshots = self._wallet_read_snapshots(wallets)
        plan_wallets: list[dict[str, Any]] = []
        collection_supply: dict[str, int] | None = None
        for wallet in wallets:
            address = wallet["address"]
            read_snapshot = (
                wallet_snapshots.get(address.lower())
                if wallet_snapshots is not None
                else None
            )
            stats = (
                dict(read_snapshot["stats"])
                if read_snapshot is not None
                else self._mint_stats(address)
            )
            if collection_supply is None:
                collection_supply = {
                    "total_supply": int(stats["total_supply"]),
                    "max_supply": int(stats["max_supply"]),
                }
            elif (
                int(stats["total_supply"]) != collection_supply["total_supply"]
                or int(stats["max_supply"]) != collection_supply["max_supply"]
            ):
                raise NftMintGuardError(
                    "getMintStats returned inconsistent collection supply"
                )
            bucket = commitments.get(address.lower(), {"reserved": 0, "confirmed": 0})
            minted = max(int(stats["minted"]), int(bucket["confirmed"]))
            reserved = int(bucket["reserved"])
            if minted + reserved + amount > self.profile.max_per_wallet:
                raise NftMintNotReady(
                    f"{wallet['slot']} would exceed {self.profile.max_per_wallet} mints"
                )
            balance = (
                int(read_snapshot["balance"])
                if read_snapshot is not None
                else _hex_int(
                    self._rpc_call("eth_getBalance", [address, "pending"])
                )
            )
            value_wei = self.profile.price_wei * amount
            worst_case_wei = value_wei + gas_limit * fee_fields["maxFeePerGas"]
            shortfall = max(0, worst_case_wei - balance)
            plan_wallets.append(
                {
                    "slot": wallet["slot"],
                    "address": address,
                    "quantity": amount,
                    "minted": minted,
                    "reserved": reserved,
                    "remaining_after_plan": (
                        self.profile.max_per_wallet - minted - reserved - amount
                    ),
                    "balance_wei": str(balance),
                    "value_wei": str(value_wei),
                    "worst_case_wei": str(worst_case_wei),
                    "required_wei": str(worst_case_wei),
                    "shortfall_wei": str(shortfall),
                    "status": "underfunded" if shortfall else "ready",
                    "calldata": encode_mint_public(
                        self.profile,
                        address,
                        amount,
                    ),
                }
            )
        supply = collection_supply or {"total_supply": 0, "max_supply": 0}
        if (
            supply["max_supply"] != self.profile.max_supply
            or supply["total_supply"] < 0
        ):
            raise NftMintGuardError("collection max supply guard mismatch")
        remaining_supply = max(0, supply["max_supply"] - supply["total_supply"])
        requested_supply = amount * len(plan_wallets)
        if remaining_supply < requested_supply:
            raise NftMintNotReady(
                "collection remaining supply is below the selected mint quantity"
            )
        digest_payload = {
            "version": 4,
            "profile": self.profile.public_dict(),
            "wallets": [
                {
                    "slot": item["slot"],
                    "address": item["address"],
                    "quantity": item["quantity"],
                    "calldata": item["calldata"],
                }
                for item in plan_wallets
            ],
            "guard": guard,
            "gas_limit": gas_limit,
            "gas_price_multiplier": multiplier,
            "reference_gas_price": gas_price,
            "max_fee_per_gas": fee_fields["maxFeePerGas"],
            "max_priority_fee_per_gas": fee_fields["maxPriorityFeePerGas"],
            "collection_supply": supply,
        }
        digest = "0x" + hashlib.sha256(
            _canonical_json(digest_payload).encode("utf-8")
        ).hexdigest()
        plan = {
            **digest_payload,
            "plan_digest": digest,
            "created_at": now,
            "expires_at": min(
                self.profile.sale_end,
                now
                + max(
                    30,
                    int(getattr(self.settings, "nft_mint_plan_ttl_seconds", 600)),
                ),
            ),
            "wallets": plan_wallets,
            "wallet_count": len(plan_wallets),
            "quantity_per_wallet": amount,
            "total_quantity": amount * len(plan_wallets),
            "total_value_wei": str(
                self.profile.price_wei * amount * len(plan_wallets)
            ),
            "total_worst_case_wei": str(
                sum(int(item["worst_case_wei"]) for item in plan_wallets)
            ),
            "remaining_supply": remaining_supply,
            "underfunded_wallets": [
                item["slot"]
                for item in plan_wallets
                if item["status"] == "underfunded"
            ],
            "sale_state": "open" if now >= self.profile.sale_start else "scheduled",
            "seconds_until_start": max(0, self.profile.sale_start - now),
            "dry_run": True,
            "keyfiles_opened": False,
            "signed": False,
            "broadcast": False,
        }
        with self._state:
            if self._closed:
                raise NftMintNotReady("NFT mint engine is closed")
            self._plans[digest] = json.loads(json.dumps(plan))
            if len(self._plans) > 20:
                oldest = min(
                    self._plans,
                    key=lambda key: int(self._plans[key].get("created_at", 0)),
                )
                self._plans.pop(oldest, None)
            self._last_event = "preview"
            self._last_error = ""
        return json.loads(json.dumps(plan))

    def _assert_plan_current(self, plan: dict[str, Any]) -> None:
        if int(plan.get("expires_at", 0)) < int(self._now()):
            raise NftMintNotReady("mint plan has expired; run preview again")
        current = self._guard_snapshot()
        previous = plan.get("guard")
        if _canonical_json(current) != _canonical_json(previous):
            raise NftMintGuardError("on-chain mint config changed; run preview again")
        commitments = self._existing_commitments()
        gas_price = _hex_int(self._rpc_call("eth_gasPrice", []))
        fee_fields = self._fee_fields(
            gas_price,
            plan.get("gas_price_multiplier"),
        )
        gas_limit = self._gas_limit(plan.get("gas_limit"))
        plan_wallets = [
            dict(wallet)
            for wallet in plan.get("wallets", [])
            if isinstance(wallet, dict)
        ]
        wallet_snapshots = self._wallet_read_snapshots(plan_wallets)
        collection_supply: dict[str, int] | None = None
        for wallet in plan_wallets:
            address = str(wallet["address"])
            read_snapshot = (
                wallet_snapshots.get(address.lower())
                if wallet_snapshots is not None
                else None
            )
            stats = (
                dict(read_snapshot["stats"])
                if read_snapshot is not None
                else self._mint_stats(address)
            )
            if collection_supply is None:
                collection_supply = {
                    "total_supply": int(stats["total_supply"]),
                    "max_supply": int(stats["max_supply"]),
                }
            elif (
                int(stats["total_supply"]) != collection_supply["total_supply"]
                or int(stats["max_supply"]) != collection_supply["max_supply"]
            ):
                raise NftMintGuardError(
                    "getMintStats returned inconsistent collection supply"
                )
            bucket = commitments.get(address.lower(), {"reserved": 0, "confirmed": 0})
            minted = max(int(stats["minted"]), int(bucket["confirmed"]))
            reserved = int(bucket["reserved"])
            quantity = int(wallet["quantity"])
            if minted + reserved + quantity > self.profile.max_per_wallet:
                raise NftMintNotReady(
                    f"{wallet['slot']} no longer has enough mint allowance"
                )
            balance = (
                int(read_snapshot["balance"])
                if read_snapshot is not None
                else _hex_int(
                    self._rpc_call("eth_getBalance", [address, "pending"])
                )
            )
            required = (
                self.profile.price_wei * quantity
                + gas_limit * fee_fields["maxFeePerGas"]
            )
            if balance < required:
                raise NftMintNotReady(
                    f"{wallet['slot']} is underfunded; run preview after funding"
                )
        supply = collection_supply or {"total_supply": 0, "max_supply": 0}
        requested = sum(int(wallet["quantity"]) for wallet in plan.get("wallets", []))
        remaining = supply["max_supply"] - supply["total_supply"]
        if supply["max_supply"] != self.profile.max_supply:
            raise NftMintGuardError("collection max supply guard mismatch")
        if remaining < requested:
            raise NftMintNotReady(
                "collection remaining supply is below the armed mint quantity"
            )

    def validate_plan(self, plan_digest: str) -> dict[str, Any]:
        """Recheck a cached preview without arming, signing or opening keyfiles."""

        digest = str(plan_digest).strip().lower()
        with self._state:
            plan = self._plans.get(digest)
            if plan is None:
                raise NftMintNotReady("unknown mint plan; run preview again")
            plan = json.loads(json.dumps(plan))
        self._assert_plan_current(plan)
        return plan

    # -- Arming, scheduling and execution ---------------------------------

    def arm(self, plan_digest: str, confirmation: str) -> dict[str, Any]:
        if confirmation != self.profile.arm_confirmation:
            raise NftMintNotReady(
                "confirmation phrase must be exactly "
                f"{self.profile.arm_confirmation}"
            )
        if not bool(getattr(self.settings, "nft_mint_live_confirmed", False)):
            raise NftMintNotReady("live NFT mint is disabled by server settings")
        digest = str(plan_digest).lower()
        with self._state:
            if self._closed:
                raise NftMintNotReady("NFT mint engine is closed")
            if self._armed:
                if digest == self._plan_digest:
                    return self.status()
                raise NftMintNotReady("another NFT mint plan is already armed")
            plan = self._plans.get(digest)
            if plan is None:
                raise NftMintNotReady("unknown mint plan; run preview again")
            plan = json.loads(json.dumps(plan))
        self._assert_plan_current(plan)
        now = int(self._now())
        campaign_id = f"{self.profile.profile_id}-{digest[2:18]}-{now}"
        cancel_event = threading.Event()
        created: list[dict[str, Any]] = []
        with self._state:
            if self._armed:
                if digest == self._plan_digest:
                    return self.status()
                raise NftMintNotReady("another NFT mint plan is already armed")
            self._generation += 1
            generation = self._generation
            self._armed = True
            self._campaign_id = campaign_id
            self._plan_digest = digest
            self._plan = plan
            self._cancel_event = cancel_event
            self._last_event = "armed"
            self._last_error = ""
            try:
                for wallet in plan["wallets"]:
                    created.append(
                        self.store.create_nft_mint_order(
                            campaign_id=campaign_id,
                            wallet_slot=str(wallet["slot"]),
                            wallet_address=str(wallet["address"]),
                            quantity=int(wallet["quantity"]),
                            value_wei=int(wallet["value_wei"]),
                            now=now,
                            status="queued",
                            metadata={
                                "profile_id": self.profile.profile_id,
                                "chain_id": self.profile.chain_id,
                                "nft_address": self.profile.nft_address,
                                "seadrop_address": self.profile.seadrop_address,
                                "fee_recipient": self.profile.fee_recipient,
                                "creator_payout_address": str(
                                    plan.get("guard", {})
                                    .get("authorization", {})
                                    .get("creator_payout_address", "")
                                ),
                                "selector": self.profile.selector,
                                "calldata": str(wallet["calldata"]),
                                "plan_digest": digest,
                                "sale_start": self.profile.sale_start,
                                "sale_end": self.profile.sale_end,
                                "gas_limit": int(plan["gas_limit"]),
                                "gas_price_multiplier": int(
                                    plan["gas_price_multiplier"]
                                ),
                                "max_fee_per_gas": int(plan["max_fee_per_gas"]),
                                "max_priority_fee_per_gas": int(
                                    plan["max_priority_fee_per_gas"]
                                ),
                            },
                        )
                    )
            except Exception:
                self._armed = False
                self._generation += 1
                cancel_event.set()
                self._campaign_id = ""
                self._plan_digest = ""
                self._plan = None
                for order in created:
                    self.store.update_nft_mint_order(
                        int(order.get("id", order.get("order_id"))),
                        now=int(self._now()),
                        status="cancelled",
                        error="ARM persistence failed before scheduling",
                    )
                raise
            coordinator = threading.Thread(
                target=self._coordinate,
                args=(generation, campaign_id, plan, created, cancel_event),
                name=f"nft-mint-{campaign_id}",
                daemon=True,
            )
            self._coordinator = coordinator
            coordinator.start()
        return self.status()

    def ARM(self, plan_digest: str, confirmation: str) -> dict[str, Any]:
        return self.arm(plan_digest, confirmation)

    def _coordinate(
        self,
        generation: int,
        campaign_id: str,
        plan: dict[str, Any],
        orders: list[dict[str, Any]],
        cancel_event: threading.Event,
    ) -> None:
        broadcast_gate = threading.Event()

        def preconnect_all(*, refresh: bool) -> None:
            preconnect_threads: list[threading.Thread] = []

            def preconnect(wallet_key: str) -> None:
                try:
                    sequencer = self._ensure_sequencer(wallet_key)
                    if sequencer is not None:
                        if refresh:
                            close = getattr(sequencer, "close", None)
                            if callable(close):
                                close()
                        sequencer.preconnect()
                except Exception as exc:
                    # A failed warm connection does not broaden authority or
                    # sign anything. Execution retries this wallet's channel,
                    # then the same raw transaction through the RPC fallback.
                    self._set_error(self._redact_error(exc))

            for wallet in plan.get("wallets", []):
                thread = threading.Thread(
                    target=preconnect,
                    args=(str(wallet.get("slot", "")),),
                    name=f"nft-mint-preconnect-{wallet.get('slot', '')}",
                    daemon=True,
                )
                thread.start()
                preconnect_threads.append(thread)
            for thread in preconnect_threads:
                thread.join()
            if preconnect_threads:
                with self._state:
                    if not self._last_error:
                        self._last_event = (
                            "sequencers_refreshed"
                            if refresh
                            else "sequencers_preconnected"
                        )

        def fail_before_signing(exc: Exception) -> None:
            error = self._redact_error(exc)
            for order in orders:
                self.store.update_nft_mint_order(
                    int(order.get("id", order.get("order_id"))),
                    now=int(self._now()),
                    status="failed",
                    error=error,
                )
            self._set_error(error)

        preconnect_all(refresh=False)
        presign_window = min(
            30.0,
            max(
                1.0,
                float(
                    getattr(
                        self.settings,
                        "nft_mint_presign_lead_seconds",
                        getattr(
                            self.settings,
                            "nft_mint_preconnect_refresh_seconds",
                            5.0,
                        ),
                    )
                ),
            ),
        )
        wait_seconds = max(0.0, float(self.profile.sale_start) - float(self._now()))
        if wait_seconds > presign_window:
            if cancel_event.wait(wait_seconds - presign_window):
                return
            if cancel_event.is_set() or self._closed:
                return
            preconnect_all(refresh=True)
        if cancel_event.is_set() or self._closed:
            return
        try:
            common_snapshot = self._execution_common_snapshot(plan)
            wallet_inputs = self._execution_wallet_inputs(plan)
        except Exception as exc:
            fail_before_signing(exc)
            return
        by_slot = {
            str(wallet["slot"]): wallet
            for wallet in plan.get("wallets", [])
            if isinstance(wallet, dict)
        }
        spawned: list[threading.Thread] = []
        for order in orders:
            if cancel_event.is_set():
                break
            wallet = by_slot.get(str(order.get("wallet_slot", "")))
            if wallet is None:
                continue
            worker = threading.Thread(
                target=self._execute_order,
                args=(
                    generation,
                    campaign_id,
                    order,
                    wallet,
                    plan,
                    common_snapshot,
                    broadcast_gate,
                    cancel_event,
                    wallet_inputs.get(str(wallet["slot"])),
                ),
                name=f"nft-mint-{wallet['slot']}",
                daemon=True,
            )
            with self._state:
                if (
                    not self._armed
                    or generation != self._generation
                    or campaign_id != self._campaign_id
                ):
                    break
                self._workers.add(worker)
            worker.start()
            spawned.append(worker)
        wait_seconds = max(0.0, float(self.profile.sale_start) - float(self._now()))
        if wait_seconds:
            cancel_event.wait(wait_seconds)
        # The only T0 coordinator action is releasing already-signed workers.
        # On DISARM the same gate releases them into the local cancellation path.
        broadcast_gate.set()
        for worker in spawned:
            worker.join()
        with self._state:
            self._workers.difference_update(spawned)
            if self._coordinator is threading.current_thread():
                self._coordinator = None
            self._state.notify_all()

    def _begin_execution(
        self,
        generation: int,
        campaign_id: str,
        cancel_event: threading.Event,
    ) -> bool:
        with self._state:
            if (
                self._closed
                or cancel_event.is_set()
                or not self._armed
                or generation != self._generation
                or campaign_id != self._campaign_id
            ):
                return False
            self._active_executions += 1
            return True

    def _end_execution(self) -> None:
        with self._state:
            self._active_executions = max(0, self._active_executions - 1)
            self._state.notify_all()

    def _may_broadcast(
        self,
        generation: int,
        campaign_id: str,
        cancel_event: threading.Event,
    ) -> bool:
        with self._state:
            return bool(
                not self._closed
                and not cancel_event.is_set()
                and self._armed
                and generation == self._generation
                and campaign_id == self._campaign_id
            )

    def _execution_common_snapshot(
        self,
        plan: dict[str, Any],
    ) -> dict[str, Any]:
        guard = self._guard_snapshot()
        if _canonical_json(guard) != _canonical_json(plan.get("guard")):
            raise NftMintGuardError(
                "on-chain mint authorization changed after ARM"
            )
        gas_price = _hex_int(self._rpc_call("eth_gasPrice", []))
        multiplier = self._gas_price_multiplier(
            plan.get("gas_price_multiplier")
        )
        fee_fields = self._fee_fields(gas_price, multiplier)
        return {
            "guard": guard,
            "gas_price": gas_price,
            "gas_limit": self._gas_limit(plan.get("gas_limit")),
            "gas_price_multiplier": multiplier,
            **fee_fields,
        }

    def _execution_snapshot(
        self,
        address: str,
        quantity: int,
        common_snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        now = int(self._now())
        if now >= self.profile.sale_end:
            raise NftMintNotReady(
                f"{self.profile.display_name} public sale has ended"
            )
        rpc = self._ensure_rpc()
        batch_call = getattr(rpc, "batch_call", None)
        if callable(batch_call):
            try:
                stats_value, nonce_value, balance_value = batch_call(
                    [
                        (
                            "eth_call",
                            [
                                {
                                    "to": self.profile.nft_address,
                                    "data": _mint_stats_call_data(
                                        self.profile,
                                        address,
                                    ),
                                },
                                "pending",
                            ],
                        ),
                        (
                            "eth_getTransactionCount",
                            [address, "pending"],
                        ),
                        (
                            "eth_getBalance",
                            [address, "pending"],
                        ),
                    ]
                )
            except Exception as exc:
                raise NftMintNotReady(
                    "wallet execution preflight RPC batch failed"
                ) from exc
            stats = self._decode_mint_stats(stats_value)
            chain_pending_nonce = _hex_int(nonce_value)
            balance = _hex_int(balance_value)
        else:
            stats = self._mint_stats(address)
            chain_pending_nonce = _hex_int(
                self._rpc_call("eth_getTransactionCount", [address, "pending"])
            )
            balance = _hex_int(
                self._rpc_call("eth_getBalance", [address, "pending"])
            )
        return self._build_execution_snapshot(
            address,
            quantity,
            common_snapshot,
            stats,
            chain_pending_nonce,
            balance,
        )

    def _build_execution_snapshot(
        self,
        address: str,
        quantity: int,
        common_snapshot: dict[str, Any],
        stats: dict[str, int],
        chain_pending_nonce: int,
        balance: int,
    ) -> dict[str, Any]:
        if int(self._now()) >= self.profile.sale_end:
            raise NftMintNotReady(
                f"{self.profile.display_name} public sale has ended"
            )
        nonce = max(
            int(chain_pending_nonce),
            self._reserved_nonce_floor(address),
        )
        if int(stats["minted"]) + quantity > self.profile.max_per_wallet:
            raise NftMintNotReady("wallet no longer has enough mint allowance")
        remaining_supply = int(stats["max_supply"]) - int(stats["total_supply"])
        if int(stats["max_supply"]) != self.profile.max_supply:
            raise NftMintGuardError("collection max supply guard mismatch")
        if remaining_supply < quantity:
            raise NftMintNotReady("collection no longer has enough remaining supply")
        gas_price = int(common_snapshot["gas_price"])
        gas_limit = int(common_snapshot["gas_limit"])
        value_wei = self.profile.price_wei * quantity
        required = value_wei + gas_limit * int(common_snapshot["maxFeePerGas"])
        if balance < required:
            raise NftMintNotReady("wallet balance fell below worst-case mint cost")
        return {
            "guard": common_snapshot["guard"],
            "stats": stats,
            "nonce": nonce,
            "chain_pending_nonce": chain_pending_nonce,
            "balance_wei": balance,
            "gas_price": gas_price,
            "gas_limit": gas_limit,
            "gas_price_multiplier": int(
                common_snapshot["gas_price_multiplier"]
            ),
            "value_wei": value_wei,
            "type": int(common_snapshot["type"]),
            "maxFeePerGas": int(common_snapshot["maxFeePerGas"]),
            "maxPriorityFeePerGas": int(
                common_snapshot["maxPriorityFeePerGas"]
            ),
        }

    def _execution_wallet_inputs(
        self,
        plan: dict[str, Any],
    ) -> dict[str, dict[str, Any]]:
        """Read all T-5 wallet inputs in bounded JSON-RPC batches."""

        rpc = self._ensure_rpc()
        batch_call = getattr(rpc, "batch_call", None)
        if not callable(batch_call):
            return {}
        wallets = [
            dict(wallet)
            for wallet in plan.get("wallets", [])
            if isinstance(wallet, dict)
        ]
        prepared: dict[str, dict[str, Any]] = {}
        for offset in range(0, len(wallets), 15):
            chunk = wallets[offset : offset + 15]
            calls: list[tuple[str, list[Any]]] = []
            for wallet in chunk:
                address = str(wallet["address"])
                calls.extend(
                    [
                        (
                            "eth_call",
                            [
                                {
                                    "to": self.profile.nft_address,
                                    "data": _mint_stats_call_data(
                                        self.profile,
                                        address,
                                    ),
                                },
                                "pending",
                            ],
                        ),
                        (
                            "eth_getTransactionCount",
                            [address, "pending"],
                        ),
                        (
                            "eth_getBalance",
                            [address, "pending"],
                        ),
                    ]
                )
            try:
                values = batch_call(calls)
            except Exception as exc:
                raise NftMintNotReady(
                    "batched T-5 wallet preflight failed"
                ) from exc
            if len(values) != len(calls):
                raise NftMintNotReady(
                    "batched T-5 wallet preflight returned incomplete data"
                )
            for index, wallet in enumerate(chunk):
                prepared[str(wallet["slot"])] = {
                    "stats": self._decode_mint_stats(values[index * 3]),
                    "chain_pending_nonce": _hex_int(
                        values[index * 3 + 1]
                    ),
                    "balance": _hex_int(values[index * 3 + 2]),
                }
        return prepared

    def _reserved_nonce_floor(self, address: str) -> int:
        """Return the first nonce not already consumed/reserved by an NFT order."""

        highest = -1
        for order in self.store.nft_mint_orders(limit=1000):
            if str(order.get("wallet_address", "")).lower() != address.lower():
                continue
            status = str(order.get("status", "")).lower()
            if status not in (_BROADCAST_STATUSES | {"confirmed", "reverted"}):
                continue
            raw_nonce = str(order.get("nonce", "")).strip()
            if not raw_nonce:
                continue
            try:
                highest = max(highest, _hex_int(raw_nonce))
            except (TypeError, ValueError):
                continue
        return highest + 1

    def _unlock_wallet(self, slot: str, expected_address: str) -> Any:
        private_key: Any | None = None
        try:
            wallet = self.wallet_pool.wallet(slot)
            if not bool(wallet.get("enabled", True)):
                raise NftMintNotReady("wallet is disabled")
            registered = str(wallet.get("address", ""))
            if registered.lower() != expected_address.lower():
                raise NftMintNotReady("wallet registry address changed")
            keyfile_path: Path = self.wallet_pool.keyfile_path(slot)
            encrypted = json.loads(keyfile_path.read_text(encoding="utf-8"))
            private_key = Account.decrypt(
                encrypted,
                str(getattr(self.settings, "wallet_keystore_password", "")),
            )
            account = Account.from_key(private_key)
            if account.address.lower() != expected_address.lower():
                raise NftMintNotReady("wallet keyfile address mismatch")
            return account
        except NftMintNotReady:
            raise
        except (WalletPoolError, OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            raise NftMintNotReady("wallet keyfile could not be unlocked") from exc
        finally:
            if private_key is not None:
                del private_key

    @staticmethod
    def _signed_raw(signed: Any) -> bytes:
        raw = getattr(
            signed,
            "raw_transaction",
            getattr(signed, "rawTransaction", None),
        )
        if raw is None:
            raise NftMintError("eth-account did not return a raw transaction")
        return bytes(raw)

    def _execute_order(
        self,
        generation: int,
        campaign_id: str,
        order: dict[str, Any],
        wallet: dict[str, Any],
        plan: dict[str, Any],
        common_snapshot: dict[str, Any],
        broadcast_gate: threading.Event,
        cancel_event: threading.Event,
        prepared_input: dict[str, Any] | None = None,
        attempt: int = 1,
        minimum_nonce: int | None = None,
    ) -> None:
        order_id = int(order.get("id", order.get("order_id")))
        slot = str(wallet["slot"])
        address = str(wallet["address"])
        quantity = int(wallet["quantity"])
        if cancel_event.is_set():
            return
        self.store.update_nft_mint_order(
            order_id,
            now=int(self._now()),
            status="preparing",
        )
        active = False
        try:
            wallet_lock = self._wallet_lock_provider(address)
            with wallet_lock:
                active = self._begin_execution(generation, campaign_id, cancel_event)
                if not active:
                    self.store.update_nft_mint_order(
                        order_id,
                        now=int(self._now()),
                        status="cancelled",
                        error="mint was disarmed before signing",
                    )
                    return
                if prepared_input is not None and attempt == 1:
                    snapshot = self._build_execution_snapshot(
                        address,
                        quantity,
                        common_snapshot,
                        dict(prepared_input["stats"]),
                        int(prepared_input["chain_pending_nonce"]),
                        int(prepared_input["balance"]),
                    )
                else:
                    snapshot = self._execution_snapshot(
                        address,
                        quantity,
                        common_snapshot,
                    )
                if (
                    minimum_nonce is not None
                    and int(snapshot["nonce"]) <= int(minimum_nonce)
                ):
                    raise NftMintNotReady(
                        "wallet pending nonce did not advance after reverted mint"
                    )
                calldata = encode_mint_public(
                    self.profile,
                    address,
                    quantity,
                )
                if calldata != str(wallet.get("calldata", "")):
                    raise NftMintGuardError("fixed mint calldata changed")
                account = self._unlock_wallet(slot, address)
                transaction = {
                    "chainId": self.profile.chain_id,
                    "nonce": int(snapshot["nonce"]),
                    "gas": int(snapshot["gas_limit"]),
                    "to": to_checksum_address(self.profile.seadrop_address),
                    "value": int(snapshot["value_wei"]),
                    "data": calldata,
                    "type": 2,
                    "maxFeePerGas": int(snapshot["maxFeePerGas"]),
                    "maxPriorityFeePerGas": int(
                        snapshot["maxPriorityFeePerGas"]
                    ),
                }
                signed = account.sign_transaction(transaction)
                expected_hash = "0x" + bytes(signed.hash).hex()
                raw = self._signed_raw(signed)
                del signed
                del account
                self.store.update_nft_mint_order(
                    order_id,
                    now=int(self._now()),
                    status="signed",
                    nonce=int(snapshot["nonce"]),
                    expected_hash=expected_hash,
                    tx_hash="",
                    block_number=0,
                    gas_used=0,
                    metadata={
                        "attempt": int(attempt),
                        "chain_id": self.profile.chain_id,
                        "nft_address": self.profile.nft_address,
                        "seadrop_address": self.profile.seadrop_address,
                        "selector": self.profile.selector,
                        "calldata": calldata,
                        "quantity": quantity,
                        "value_wei": str(snapshot["value_wei"]),
                        "gas_limit": int(snapshot["gas_limit"]),
                        "gas_price_multiplier": int(
                            snapshot["gas_price_multiplier"]
                        ),
                        "max_fee_per_gas": int(snapshot["maxFeePerGas"]),
                        "max_priority_fee_per_gas": int(
                            snapshot["maxPriorityFeePerGas"]
                        ),
                        "minted_before": int(snapshot["stats"]["minted"]),
                        "chain_pending_nonce": int(
                            snapshot["chain_pending_nonce"]
                        ),
                    },
                )
                retry_context = {
                    "generation": generation,
                    "campaign_id": campaign_id,
                    "order": order,
                    "wallet": wallet,
                    "plan": plan,
                    "cancel_event": cancel_event,
                    "attempt": int(attempt),
                    "nonce": int(snapshot["nonce"]),
                }
                broadcast_gate.wait()
                if not self._may_broadcast(
                    generation,
                    campaign_id,
                    cancel_event,
                ):
                    del raw
                    self.store.update_nft_mint_order(
                        order_id,
                        now=int(self._now()),
                        status="cancelled",
                        error="mint was disarmed after signing and before broadcast",
                    )
                    return
                try:
                    returned, broadcast_channel = self._broadcast(
                        raw,
                        expected_hash,
                        slot,
                    )
                except Exception as exc:
                    del raw
                    self.store.update_nft_mint_order(
                        order_id,
                        now=int(self._now()),
                        status="broadcast_unknown",
                        expected_hash=expected_hash,
                        tx_hash=expected_hash,
                        error=(
                            "broadcast response was uncertain; reconciling the "
                            "deterministic transaction hash"
                        ),
                    )
                    self._set_error(self._redact_error(exc))
                    self._start_monitor(
                        order_id,
                        expected_hash,
                        "broadcast_unknown",
                        retry_context=retry_context,
                    )
                    return
                del raw
                self.store.update_nft_mint_order(
                    order_id,
                    now=int(self._now()),
                    status="pending",
                    expected_hash=expected_hash,
                    tx_hash=returned,
                    error="",
                    metadata={"broadcast_channel": broadcast_channel},
                )
                with self._state:
                    self._last_event = "broadcast"
                    self._last_error = ""
                self._start_monitor(
                    order_id,
                    returned,
                    "pending",
                    retry_context=retry_context,
                )
        except Exception as exc:
            error = self._redact_error(exc)
            self.store.update_nft_mint_order(
                order_id,
                now=int(self._now()),
                status="failed",
                error=error,
            )
            self._set_error(error)
        finally:
            if active:
                self._end_execution()

    def _set_error(self, message: str) -> None:
        with self._state:
            self._last_error = str(message)
            self._last_event = "error"

    # -- Receipt monitoring and restart reconciliation --------------------

    def _start_monitor(
        self,
        order_id: int,
        tx_hash: str,
        initial_status: str,
        *,
        retry_context: dict[str, Any] | None = None,
    ) -> None:
        monitor = threading.Thread(
            target=self._monitor_receipt,
            args=(order_id, tx_hash, initial_status, retry_context),
            name=f"nft-mint-receipt-{order_id}",
            daemon=True,
        )
        with self._state:
            if self._closed:
                return
            self._monitors.add(monitor)
        monitor.start()

    def _monitor_receipt(
        self,
        order_id: int,
        tx_hash: str,
        initial_status: str,
        retry_context: dict[str, Any] | None = None,
    ) -> None:
        timeout = max(
            0.0,
            float(getattr(self.settings, "receipt_timeout_seconds", 90)),
        )
        poll = max(
            0.01,
            float(getattr(self.settings, "nft_mint_receipt_poll_seconds", 0.4)),
        )
        deadline = time.monotonic() + timeout
        try:
            while not self._closed:
                receipt = self._rpc_call(
                    "eth_getTransactionReceipt",
                    [tx_hash],
                )
                if isinstance(receipt, dict):
                    status = self._persist_receipt(order_id, tx_hash, receipt)
                    if status == "reverted" and retry_context is not None:
                        self._retry_after_confirmed_revert(
                            order_id,
                            tx_hash,
                            receipt,
                            retry_context,
                        )
                    return
                if time.monotonic() >= deadline:
                    if initial_status != "broadcast_unknown":
                        self.store.update_nft_mint_order(
                            order_id,
                            now=int(self._now()),
                            status="pending",
                            expected_hash=tx_hash,
                            tx_hash=tx_hash,
                            error="receipt is still pending",
                        )
                    return
                time.sleep(min(poll, max(0.0, deadline - time.monotonic())))
        except Exception as exc:
            self._set_error(self._redact_error(exc))
        finally:
            current = threading.current_thread()
            with self._state:
                self._monitors.discard(current)
                self._state.notify_all()

    def _retry_after_confirmed_revert(
        self,
        order_id: int,
        tx_hash: str,
        receipt: dict[str, Any],
        context: dict[str, Any],
    ) -> None:
        attempt = int(context.get("attempt", 1))
        if attempt >= 2:
            return
        generation = int(context["generation"])
        campaign_id = str(context["campaign_id"])
        cancel_event = context["cancel_event"]
        if not isinstance(cancel_event, threading.Event):
            return
        claim = (int(order_id), str(tx_hash).lower())
        with self._state:
            if claim in self._retry_claims:
                return
            if not bool(
                getattr(self.settings, "nft_mint_live_confirmed", False)
            ):
                return
            self._retry_claims.add(claim)
        if not self._may_broadcast(generation, campaign_id, cancel_event):
            return
        plan = dict(context["plan"])
        try:
            common_snapshot = self._execution_common_snapshot(plan)
        except Exception as exc:
            error = "automatic retry preflight failed: " + self._redact_error(exc)
            self.store.update_nft_mint_order(
                order_id,
                now=int(self._now()),
                status="reverted",
                error=error,
            )
            self._set_error(error)
            return
        if not self._may_broadcast(generation, campaign_id, cancel_event):
            return
        self.store.update_nft_mint_order(
            order_id,
            now=int(self._now()),
            status="preparing",
            error="",
            metadata={
                "retry_count": 1,
                "retry_reason": "confirmed_revert",
                "retry_of_tx_hash": tx_hash,
                "attempt_1_nonce": int(context["nonce"]),
                "attempt_1_receipt": _safe_receipt(receipt),
            },
        )
        broadcast_gate = threading.Event()
        broadcast_gate.set()
        self._execute_order(
            generation,
            campaign_id,
            dict(context["order"]),
            dict(context["wallet"]),
            plan,
            common_snapshot,
            broadcast_gate,
            cancel_event,
            attempt=2,
            minimum_nonce=int(context["nonce"]),
        )

    def _persist_receipt(
        self,
        order_id: int,
        tx_hash: str,
        receipt: dict[str, Any],
    ) -> str:
        if "status" not in receipt:
            raise NftMintError("mint receipt is missing status")
        status_value = _hex_int(receipt["status"])
        if status_value not in {0, 1}:
            raise NftMintError("mint receipt returned an invalid status")
        receipt_hash = str(receipt.get("transactionHash", ""))
        if not receipt_hash or receipt_hash.lower() != str(tx_hash).lower():
            raise NftMintError("mint receipt transaction hash mismatch")
        block_number = _hex_int(receipt.get("blockNumber", 0))
        if block_number < 1:
            raise NftMintError("mint receipt is not included in a block")
        status = "confirmed" if status_value == 1 else "reverted"
        gas_used = _hex_int(receipt.get("gasUsed", 0))
        self.store.update_nft_mint_order(
            order_id,
            now=int(self._now()),
            status=status,
            expected_hash=tx_hash,
            tx_hash=receipt_hash,
            block_number=block_number,
            gas_used=gas_used,
            error="" if status == "confirmed" else "mint transaction reverted",
            metadata={"receipt": _safe_receipt(receipt)},
        )
        with self._state:
            self._last_event = status
            if status == "confirmed":
                self._last_error = ""
        return status

    def _recover_inflight_orders(self) -> None:
        try:
            orders = self.store.inflight_nft_mint_orders(limit=1000)
        except (AttributeError, RuntimeError):
            return
        for order in orders:
            metadata = order.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            profile_id = str(metadata.get("profile_id", "")).strip()
            if profile_id:
                if profile_id != self.profile.profile_id:
                    continue
            elif self.profile.profile_id != ROUNS_PROFILE.profile_id:
                # Legacy untagged rows belong to the original Rouns engine.
                continue
            order_id = int(order.get("id", order.get("order_id", 0)) or 0)
            if order_id < 1:
                continue
            status = str(order.get("status", "")).lower()
            tx_hash = str(
                order.get("tx_hash")
                or order.get("expected_hash")
                or ""
            )
            if status in _UNBROADCAST_STATUSES or (status == "signed" and not tx_hash):
                self.store.update_nft_mint_order(
                    order_id,
                    now=int(self._now()),
                    status="cancelled",
                    error="process restarted before broadcast; mint remains disarmed",
                )
                continue
            if status not in _BROADCAST_STATUSES or not tx_hash:
                continue
            try:
                receipt = self._rpc_call(
                    "eth_getTransactionReceipt",
                    [tx_hash],
                )
                if isinstance(receipt, dict):
                    self._persist_receipt(order_id, tx_hash, receipt)
                    continue
                transaction = self._rpc_call(
                    "eth_getTransactionByHash",
                    [tx_hash],
                )
                if isinstance(transaction, dict):
                    self.store.update_nft_mint_order(
                        order_id,
                        now=int(self._now()),
                        status="pending",
                        expected_hash=tx_hash,
                        tx_hash=tx_hash,
                        error="",
                    )
                    self._start_monitor(order_id, tx_hash, "pending")
                elif status == "signed":
                    self.store.update_nft_mint_order(
                        order_id,
                        now=int(self._now()),
                        status="cancelled",
                        error=(
                            "process restarted after signing but no broadcast "
                            "was observable; mint remains disarmed"
                        ),
                    )
                else:
                    self.store.update_nft_mint_order(
                        order_id,
                        now=int(self._now()),
                        status="broadcast_unknown",
                        expected_hash=tx_hash,
                        tx_hash=tx_hash,
                        error="broadcast remains uncertain after restart",
                    )
                    self._start_monitor(order_id, tx_hash, "broadcast_unknown")
            except Exception as exc:
                self._set_error(self._redact_error(exc))

    # -- Public lifecycle --------------------------------------------------

    def disarm(self) -> dict[str, Any]:
        with self._state:
            if not self._armed:
                return self.status()
            campaign_id = self._campaign_id
            cancel_event = self._cancel_event
            coordinator = self._coordinator
            self._armed = False
            self._generation += 1
            self._last_event = "disarmed"
            if cancel_event is not None:
                cancel_event.set()
        if coordinator is not None and coordinator is not threading.current_thread():
            coordinator.join()
        with self._state:
            while self._active_executions:
                self._state.wait(timeout=0.1)
            workers = list(self._workers)
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join()
        for order in self.store.nft_mint_orders(
            limit=1000,
            campaign_id=campaign_id or None,
        ):
            if str(order.get("status", "")).lower() in _UNBROADCAST_STATUSES:
                self.store.update_nft_mint_order(
                    int(order.get("id", order.get("order_id"))),
                    now=int(self._now()),
                    status="cancelled",
                    error="mint was disarmed before signing",
                )
        return self.status()

    def status(self) -> dict[str, Any]:
        with self._state:
            campaign_id = self._campaign_id
            now = int(self._now())
            current_plan = (
                json.loads(json.dumps(self._plan))
                if self._armed and self._plan is not None
                else None
            )
            payload = {
                "profile": self.profile.public_dict(),
                "confirmation_phrase": self.profile.arm_confirmation,
                "armed": self._armed,
                "closed": self._closed,
                "campaign_id": campaign_id,
                "plan_digest": self._plan_digest,
                "sale_state": (
                    "scheduled"
                    if now < self.profile.sale_start
                    else "open"
                    if now < self.profile.sale_end
                    else "ended"
                ),
                "seconds_until_start": max(0, self.profile.sale_start - now),
                "active_executions": self._active_executions,
                "last_event": self._last_event,
                "error": self._last_error,
                "plan": current_plan,
                "rpc": self._rpc_route_status(),
            }
        if campaign_id:
            payload["orders"] = self.store.nft_mint_orders(
                limit=100,
                campaign_id=campaign_id,
            )
        else:
            rows = self.store.nft_mint_orders(limit=500)
            payload["orders"] = [
                order
                for order in rows
                if str(
                    (
                        order.get("metadata")
                        if isinstance(order.get("metadata"), dict)
                        else {}
                    ).get("profile_id", "")
                )
                in {
                    self.profile.profile_id,
                    "" if self.profile.profile_id == ROUNS_PROFILE.profile_id else "-",
                }
            ][:100]
        return payload

    def close(self) -> None:
        self.disarm()
        with self._state:
            self._closed = True
            monitors = list(self._monitors)
            rpc = self._rpc if self._owns_rpc else None
            sequencers = (
                list({id(item): item for item in self._sequencers.values()}.values())
                if self._owns_sequencer
                else []
            )
            self._state.notify_all()
        for monitor in monitors:
            if monitor is not threading.current_thread():
                monitor.join(timeout=0.2)
        if rpc is not None:
            close = getattr(rpc, "close", None)
            if callable(close):
                close()
        for sequencer in sequencers:
            close = getattr(sequencer, "close", None)
            if callable(close):
                close()
        with self._state:
            self._rpc = None
            self._sequencers.clear()
            self._injected_sequencer = None


__all__ = [
    "FUNKY_MATES_PROFILE",
    "HOOD_DOODS_PROFILE",
    "NFT_MINT_MAX_WALLETS",
    "NFT_MINT_PORTFOLIO_CONFIRMATION",
    "NFT_MINT_PORTFOLIO_PROFILE_IDS",
    "NFT_MINT_PROFILES",
    "NftMintEngine",
    "NftMintError",
    "NftMintGuardError",
    "NftMintNotReady",
    "ROUNS_ARM_CONFIRMATION",
    "ROUNS_PROFILE",
    "ROBINHOOD_SEALS_PROFILE",
    "ROBINPOPS_PROFILE",
    "RounsMintProfile",
    "encode_mint_public",
    "encode_rouns_mint_public",
]
