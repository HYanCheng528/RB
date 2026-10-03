from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from Crypto.Hash import keccak as crypto_keccak
from eth_abi import decode, encode
from eth_account.messages import encode_defunct
from eth_utils import keccak, to_checksum_address

from .metadata import PreparedImage


NOXA_API_BASE = "https://api.noxa.fi/api"
NOXA_FACTORY_ADDRESS = "0xDd84fDdEA1206115B37dbBC0ba5721530E1bA9C5"
NOXA_LAUNCH_FEE_WEI = 500_000_000_000_000
NOXA_CONFIG_ID = 0
NOXA_DEX_ID = 0
NOXA_VANITY_SUFFIX = 0x4663
NOXA_VANITY_MAX_ITERATIONS = 3_000_000
NOXA_TOKEN_PARAMS_TYPE = (
    "(string,string,string,string,(string,string,string,string,string))"
)
NOXA_LAUNCH_TOKEN_SIGNATURE = (
    f"launchToken({NOXA_TOKEN_PARAMS_TYPE},uint256,uint256,bytes32)"
)
NOXA_PREVIEW_INIT_CODE_HASH_SIGNATURE = (
    f"previewInitCodeHash({NOXA_TOKEN_PARAMS_TYPE},uint256,uint256)"
)
NOXA_LAUNCH_CONFIG_SIGNATURE = "launchConfigs(uint256)"

NOXA_LAUNCH_TOKEN_SELECTOR = keccak(text=NOXA_LAUNCH_TOKEN_SIGNATURE)[:4]
NOXA_PREVIEW_INIT_CODE_HASH_SELECTOR = keccak(
    text=NOXA_PREVIEW_INIT_CODE_HASH_SIGNATURE
)[:4]
NOXA_LAUNCH_CONFIG_SELECTOR = keccak(text=NOXA_LAUNCH_CONFIG_SIGNATURE)[:4]


class NoxaLaunchError(RuntimeError):
    pass


@dataclass(frozen=True)
class NoxaPinnedMetadata:
    metadata_uri: str
    image_uri: str


@dataclass(frozen=True)
class NoxaLaunchConfig:
    supply: int
    max_wallet_bps: int
    max_tx_bps: int
    restriction_seconds: int
    initial_tick: int
    launch_fee_wei: int
    observation_cardinality: int
    exists: bool


def normalize_launch_platform(value: Any) -> str:
    platform = str(value or "flap").strip().lower()
    if platform not in {"flap", "noxa"}:
        raise ValueError("launch platform must be flap or noxa")
    return platform


def _source_url(proposal: dict[str, Any]) -> str:
    for value in proposal.get("source_urls", []):
        url = str(value).strip()
        if url.startswith(("https://", "http://")):
            return url
    return ""


def noxa_socials(proposal: dict[str, Any]) -> dict[str, str]:
    source_url = _source_url(proposal)
    twitter = source_url if "x.com/" in source_url.lower() else ""
    return {
        "telegram": str(proposal.get("telegram_url", "")).strip(),
        "twitter": twitter,
        "discord": str(proposal.get("discord_url", "")).strip(),
        "website": str(proposal.get("website_url", "")).strip(),
        "farcaster": str(proposal.get("farcaster_url", "")).strip(),
    }


def noxa_token_params(
    proposal: dict[str, Any],
    logo_uri: str,
) -> tuple[str, str, str, str, tuple[str, str, str, str, str]]:
    name = str(proposal.get("name") or "Meme").strip()[:40] or "Meme"
    symbol = str(proposal.get("symbol") or "MEME").strip().lstrip("$")[:10]
    symbol = symbol or "MEME"
    description = str(proposal.get("description") or name).strip()[:500] or name
    socials = noxa_socials(proposal)
    return (
        name,
        symbol,
        str(logo_uri).strip(),
        description,
        (
            socials["telegram"],
            socials["twitter"],
            socials["discord"],
            socials["website"],
            socials["farcaster"],
        ),
    )


def encode_preview_init_code_hash(
    params: tuple[str, str, str, str, tuple[str, str, str, str, str]],
    config_id: int = NOXA_CONFIG_ID,
    dex_id: int = NOXA_DEX_ID,
) -> bytes:
    return NOXA_PREVIEW_INIT_CODE_HASH_SELECTOR + encode(
        [NOXA_TOKEN_PARAMS_TYPE, "uint256", "uint256"],
        [params, int(config_id), int(dex_id)],
    )


def encode_launch_token(
    params: tuple[str, str, str, str, tuple[str, str, str, str, str]],
    salt: bytes,
    config_id: int = NOXA_CONFIG_ID,
    dex_id: int = NOXA_DEX_ID,
) -> bytes:
    if len(salt) != 32:
        raise ValueError("NOXA salt must be exactly 32 bytes")
    return NOXA_LAUNCH_TOKEN_SELECTOR + encode(
        [NOXA_TOKEN_PARAMS_TYPE, "uint256", "uint256", "bytes32"],
        [params, int(config_id), int(dex_id), salt],
    )


def encode_launch_config(config_id: int = NOXA_CONFIG_ID) -> bytes:
    return NOXA_LAUNCH_CONFIG_SELECTOR + encode(["uint256"], [int(config_id)])


def decode_launch_config(value: bytes | str) -> NoxaLaunchConfig:
    payload = bytes.fromhex(value.removeprefix("0x")) if isinstance(value, str) else value
    fields = decode(
        ["uint256", "uint16", "uint16", "uint32", "int24", "uint256", "uint16", "bool"],
        payload,
    )
    return NoxaLaunchConfig(
        supply=int(fields[0]),
        max_wallet_bps=int(fields[1]),
        max_tx_bps=int(fields[2]),
        restriction_seconds=int(fields[3]),
        initial_tick=int(fields[4]),
        launch_fee_wei=int(fields[5]),
        observation_cardinality=int(fields[6]),
        exists=bool(fields[7]),
    )


def predict_token_address(
    factory_address: str,
    salt: bytes,
    init_code_hash: bytes,
) -> str:
    factory = bytes.fromhex(factory_address.removeprefix("0x"))
    if len(factory) != 20:
        raise ValueError("NOXA factory must be a 20-byte address")
    if len(salt) != 32 or len(init_code_hash) != 32:
        raise ValueError("NOXA salt and init code hash must be 32 bytes")
    digest = keccak(b"\xff" + factory + salt + init_code_hash)
    return to_checksum_address(digest[-20:])


def find_vanity_salt(
    factory_address: str,
    init_code_hash: bytes | str,
    *,
    max_iterations: int = NOXA_VANITY_MAX_ITERATIONS,
) -> tuple[bytes, str, int]:
    factory = bytes.fromhex(factory_address.removeprefix("0x"))
    init_hash = (
        bytes.fromhex(init_code_hash.removeprefix("0x"))
        if isinstance(init_code_hash, str)
        else init_code_hash
    )
    if len(factory) != 20:
        raise ValueError("NOXA factory must be a 20-byte address")
    if len(init_hash) != 32:
        raise ValueError("NOXA init code hash must be 32 bytes")
    limit = max(1, int(max_iterations))
    prefix = b"\xff" + factory
    for counter in range(limit):
        salt = counter.to_bytes(32, "big")
        hasher = crypto_keccak.new(digest_bits=256)
        hasher.update(prefix + salt + init_hash)
        digest = hasher.digest()
        if int.from_bytes(digest[-2:], "big") == NOXA_VANITY_SUFFIX:
            return salt, to_checksum_address(digest[-20:]), counter + 1
    raise NoxaLaunchError(
        f"no NOXA 4663 salt found within {limit} iterations"
    )


class NoxaMetadataClient:
    def __init__(self, api_base: str = NOXA_API_BASE, timeout: int = 25) -> None:
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout

    def _request(
        self,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body = None
        method = "GET"
        if payload is not None:
            body = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            method = "POST"
        request = Request(
            f"{self.api_base}{path}",
            data=body,
            method=method,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "HotspotRadar/1.0",
            },
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                value = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = ""
            try:
                detail = exc.read(2_048).decode("utf-8", errors="replace")
            except OSError:
                pass
            raise NoxaLaunchError(
                f"NOXA metadata API rejected {path}: HTTP {exc.code} {detail}".strip()
            ) from exc
        except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise NoxaLaunchError(
                f"NOXA metadata API failed for {path}: {exc}"
            ) from exc
        if not isinstance(value, dict):
            raise NoxaLaunchError("NOXA metadata API returned a non-object response")
        return value

    @staticmethod
    def _content_payload(
        proposal: dict[str, Any],
        image_data_url: str,
    ) -> dict[str, Any]:
        socials = {
            key: value
            for key, value in sorted(noxa_socials(proposal).items())
            if value
        }
        params = noxa_token_params(proposal, "")
        return {
            "name": params[0],
            "symbol": params[1],
            "description": params[3],
            "socials": socials,
            "image": image_data_url,
        }

    def pin(
        self,
        proposal: dict[str, Any],
        image: PreparedImage,
        account: Any,
    ) -> NoxaPinnedMetadata:
        image_data_url = (
            f"data:{image.content_type};base64,"
            + base64.b64encode(image.data).decode("ascii")
        )
        content = self._content_payload(proposal, image_data_url)
        canonical = json.dumps(
            content,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        content_hash = "0x" + hashlib.sha256(canonical).hexdigest()
        nonce = self._request("/launch/pin-nonce")
        nonce_value = str(nonce.get("nonce", "")).strip()
        expiry = int(nonce.get("expiry", 0) or 0)
        if not nonce_value or expiry <= 0:
            raise NoxaLaunchError("NOXA pin nonce response is incomplete")
        message = (
            "Noxa pin\n"
            f"content: {content_hash}\n"
            f"nonce: {nonce_value}\n"
            f"expiry: {expiry}"
        )
        signed = account.sign_message(encode_defunct(text=message))
        signature = "0x" + bytes(signed.signature).hex()
        response = self._request(
            "/launch/pin",
            {
                **content,
                "author": account.address,
                "signature": signature,
                "nonce": nonce_value,
                "expiry": expiry,
            },
        )
        metadata_uri = str(response.get("metadataUri", "")).strip()
        image_uri = str(response.get("imageUri") or metadata_uri).strip()
        if not metadata_uri or not image_uri:
            raise NoxaLaunchError("NOXA pin response returned no IPFS URI")
        return NoxaPinnedMetadata(metadata_uri=metadata_uri, image_uri=image_uri)
