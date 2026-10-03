from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen


MAX_METADATA_BYTES = 256 * 1024
_IMAGE_KEYS = (
    "image",
    "image_url",
    "imageUrl",
    "logo",
    "logo_url",
    "logoUrl",
    "thumbnail",
    "thumbnail_url",
    "thumbnailUrl",
)


@dataclass(frozen=True)
class ResolvedMediaReference:
    source_url: str
    image_url: str
    status: str
    error: str = ""


def normalize_media_url(value: Any, *, base_url: str = "") -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    lowered = raw.lower()
    if lowered.startswith("ipfs://"):
        raw = "https://ipfs.io/ipfs/" + raw[7:].lstrip("/")
    elif lowered.startswith("ar://"):
        raw = "https://arweave.net/" + raw[5:].lstrip("/")
    elif base_url:
        raw = urljoin(base_url, raw)

    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return ""
    if parsed.username or parsed.password:
        return ""
    hostname = parsed.hostname.rstrip(".").lower()
    if hostname == "localhost" or hostname.endswith((".localhost", ".local")):
        return ""
    try:
        address = ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        return ""
    return raw


def looks_like_metadata_url(value: str) -> bool:
    parsed = urlsplit(str(value or ""))
    path = parsed.path.lower()
    hostname = (parsed.hostname or "").lower()
    return (
        path.endswith(".json")
        or "/metadata/" in path
        or path.endswith("/metadata")
        or (hostname.startswith("metadata.") and "/images/" not in path)
    )


def _first_media_value(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, Mapping):
        for key in ("url", "uri", "src", "href"):
            nested = value.get(key)
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
    return ""


def extract_metadata_image(value: Any, *, base_url: str = "") -> str:
    if not isinstance(value, Mapping):
        return ""
    for key in _IMAGE_KEYS:
        candidate = _first_media_value(value.get(key))
        normalized = normalize_media_url(candidate, base_url=base_url)
        if normalized:
            return normalized

    for key in ("metadata", "properties", "data", "token"):
        nested = value.get(key)
        candidate = extract_metadata_image(nested, base_url=base_url)
        if candidate:
            return candidate

    properties = value.get("properties")
    files = properties.get("files") if isinstance(properties, Mapping) else None
    if not isinstance(files, list):
        files = value.get("files")
    if isinstance(files, list):
        for item in files:
            candidate = normalize_media_url(
                _first_media_value(item),
                base_url=base_url,
            )
            if candidate:
                return candidate
    return ""


def metadata_image_from_bytes(payload: bytes, *, base_url: str) -> str:
    if not payload or len(payload) > MAX_METADATA_BYTES:
        return ""
    try:
        value = json.loads(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    return extract_metadata_image(value, base_url=base_url)


def _request_metadata_json(url: str, *, timeout: float) -> Any:
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 HotspotRadar/1.0",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        payload = response.read(MAX_METADATA_BYTES + 1)
    if len(payload) > MAX_METADATA_BYTES:
        raise ValueError("metadata_too_large")
    return json.loads(payload.decode("utf-8-sig"))


def resolve_media_reference(
    value: Any,
    *,
    timeout: float = 2.0,
    fetch_json: Callable[[str], Any] | None = None,
) -> ResolvedMediaReference:
    source_url = normalize_media_url(value)
    if not str(value or "").strip():
        return ResolvedMediaReference("", "", "missing", "source_media_missing")
    if not source_url:
        return ResolvedMediaReference(
            str(value or "").strip(),
            "",
            "unavailable",
            "source_media_url_invalid",
        )
    if not looks_like_metadata_url(source_url):
        return ResolvedMediaReference(source_url, source_url, "direct")

    try:
        payload = (
            fetch_json(source_url)
            if fetch_json is not None
            else _request_metadata_json(source_url, timeout=max(0.2, timeout))
        )
    except HTTPError as exc:
        return ResolvedMediaReference(
            source_url,
            "",
            "unavailable",
            f"metadata_http_{exc.code}",
        )
    except (URLError, TimeoutError, OSError):
        return ResolvedMediaReference(
            source_url,
            "",
            "unavailable",
            "metadata_request_failed",
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return ResolvedMediaReference(
            source_url,
            "",
            "unavailable",
            "metadata_invalid_json",
        )

    image_url = extract_metadata_image(payload, base_url=source_url)
    if not image_url or image_url == source_url:
        return ResolvedMediaReference(
            source_url,
            "",
            "unavailable",
            "metadata_image_missing",
        )
    return ResolvedMediaReference(source_url, image_url, "resolved")
