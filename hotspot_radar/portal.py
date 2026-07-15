from __future__ import annotations

import hashlib
from dataclasses import dataclass

from eth_abi import decode, encode
from eth_utils import keccak, to_checksum_address


ROBINHOOD_CHAIN_ID = 4663
FLAP_PORTAL_ADDRESS = "0x26605f322f7ff986f381bb9a6e3f5dab0beaeb09"
FLAP_TAX_TOKEN_V3_IMPL = "0x7777c8743c88b3aff3cf262135bef2c8b2e83333"
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
ZERO_BYTES32 = b"\x00" * 32

NEW_TOKEN_V6_TYPES = (
    "string",
    "string",
    "string",
    "uint8",
    "bytes32",
    "uint8",
    "address",
    "uint256",
    "address",
    "bytes",
    "bytes32",
    "bytes",
    "uint8",
    "uint8",
    "uint16",
    "uint16",
    "uint64",
    "uint64",
    "uint16",
    "uint16",
    "uint16",
    "uint16",
    "uint256",
    "address",
    "address",
    "uint8",
)
NEW_TOKEN_V6_TUPLE = f"({','.join(NEW_TOKEN_V6_TYPES)})"
NEW_TOKEN_V6_SIGNATURE = f"newTokenV6({NEW_TOKEN_V6_TUPLE})"
NEW_TOKEN_V6_SELECTOR = keccak(text=NEW_TOKEN_V6_SIGNATURE)[:4]

CLONE_PREFIX = bytes.fromhex("3d602d80600a3d3981f3363d3d373d3d3d363d73")
CLONE_SUFFIX = bytes.fromhex("5af43d82803e903d91602b57fd5bf3")


@dataclass(frozen=True)
class NewTokenV6Params:
    name: str
    symbol: str
    meta: str
    dex_thresh: int
    salt: bytes
    migrator_type: int
    quote_token: str
    quote_amount: int
    beneficiary: str
    permit_data: bytes = b""
    extension_id: bytes = ZERO_BYTES32
    extension_data: bytes = b""
    dex_id: int = 0
    lp_fee_profile: int = 0
    buy_tax_rate: int = 200
    sell_tax_rate: int = 200
    tax_duration: int = 3_153_600_000
    anti_farmer_duration: int = 2_592_000
    market_bps: int = 10_000
    deflation_bps: int = 0
    dividend_bps: int = 0
    lp_bps: int = 0
    minimum_share_balance: int = 0
    dividend_token: str = ZERO_ADDRESS
    commission_receiver: str = ZERO_ADDRESS
    token_version: int = 6

    def as_tuple(self) -> tuple[object, ...]:
        if len(self.salt) != 32:
            raise ValueError("salt must be exactly 32 bytes")
        if len(self.extension_id) != 32:
            raise ValueError("extension_id must be exactly 32 bytes")
        if not self.name.strip() or not self.symbol.strip() or not self.meta.strip():
            raise ValueError("name, symbol and metadata CID are required")
        if self.quote_amount < 0:
            raise ValueError("quote amount cannot be negative")
        if (
            self.market_bps + self.deflation_bps + self.dividend_bps + self.lp_bps
            != 10_000
        ):
            raise ValueError("tax distribution must total 10000 bps")
        return (
            self.name,
            self.symbol,
            self.meta,
            self.dex_thresh,
            self.salt,
            self.migrator_type,
            self.quote_token,
            self.quote_amount,
            self.beneficiary,
            self.permit_data,
            self.extension_id,
            self.extension_data,
            self.dex_id,
            self.lp_fee_profile,
            self.buy_tax_rate,
            self.sell_tax_rate,
            self.tax_duration,
            self.anti_farmer_duration,
            self.market_bps,
            self.deflation_bps,
            self.dividend_bps,
            self.lp_bps,
            self.minimum_share_balance,
            self.dividend_token,
            self.commission_receiver,
            self.token_version,
        )


def encode_new_token_v6(params: NewTokenV6Params) -> bytes:
    return NEW_TOKEN_V6_SELECTOR + encode([NEW_TOKEN_V6_TUPLE], [params.as_tuple()])


def decode_new_token_v6(calldata: bytes | str) -> tuple[object, ...]:
    raw = (
        bytes.fromhex(calldata.removeprefix("0x"))
        if isinstance(calldata, str)
        else calldata
    )
    if raw[:4] != NEW_TOKEN_V6_SELECTOR:
        raise ValueError("calldata is not newTokenV6")
    return tuple(decode([NEW_TOKEN_V6_TUPLE], raw[4:])[0])


def clone_init_code(implementation: str = FLAP_TAX_TOKEN_V3_IMPL) -> bytes:
    address = bytes.fromhex(implementation.removeprefix("0x"))
    if len(address) != 20:
        raise ValueError("implementation must be a 20-byte address")
    return CLONE_PREFIX + address + CLONE_SUFFIX


def predict_clone_address(
    salt: bytes,
    *,
    portal_address: str = FLAP_PORTAL_ADDRESS,
    implementation: str = FLAP_TAX_TOKEN_V3_IMPL,
) -> str:
    if len(salt) != 32:
        raise ValueError("salt must be exactly 32 bytes")
    deployer = bytes.fromhex(portal_address.removeprefix("0x"))
    if len(deployer) != 20:
        raise ValueError("portal address must be 20 bytes")
    digest = keccak(
        bytes([0xFF]) + deployer + salt + keccak(clone_init_code(implementation))
    )
    return to_checksum_address("0x" + digest[-20:].hex())


def find_vanity_salt(
    seed: bytes | str,
    *,
    suffix: str = "7777",
    portal_address: str = FLAP_PORTAL_ADDRESS,
    implementation: str = FLAP_TAX_TOKEN_V3_IMPL,
    max_attempts: int = 1_000_000,
) -> tuple[bytes, str, int]:
    normalized_suffix = suffix.lower().removeprefix("0x")
    if len(normalized_suffix) != 4 or any(
        value not in "0123456789abcdef" for value in normalized_suffix
    ):
        raise ValueError("vanity suffix must contain four hexadecimal characters")
    source = seed.encode("utf-8") if isinstance(seed, str) else seed
    salt = keccak(source if len(source) == 32 else hashlib.sha256(source).digest())
    init_hash = keccak(clone_init_code(implementation))
    deployer = bytes.fromhex(portal_address.removeprefix("0x"))
    for attempt in range(1, max_attempts + 1):
        digest = keccak(bytes([0xFF]) + deployer + salt + init_hash)
        address = "0x" + digest[-20:].hex()
        if address.endswith(normalized_suffix):
            return salt, to_checksum_address(address), attempt
        salt = keccak(salt)
    raise RuntimeError(f"no {normalized_suffix} salt found in {max_attempts} attempts")


def build_launch_params(
    *,
    name: str,
    symbol: str,
    metadata_cid: str,
    beneficiary: str,
    salt: bytes,
    quote_amount_wei: int = 1_000_000_000_000,
    tax_rate_bps: int = 200,
) -> NewTokenV6Params:
    return NewTokenV6Params(
        name=name[:64],
        symbol=symbol[:16],
        meta=metadata_cid,
        dex_thresh=1,
        salt=salt,
        migrator_type=1,
        quote_token=ZERO_ADDRESS,
        quote_amount=quote_amount_wei,
        beneficiary=beneficiary,
        buy_tax_rate=tax_rate_bps,
        sell_tax_rate=tax_rate_bps,
    )
