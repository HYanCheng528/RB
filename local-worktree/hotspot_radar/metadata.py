from __future__ import annotations

import hashlib
import io
import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from PIL import (
    Image,
    ImageDraw,
    ImageEnhance,
    ImageFont,
    ImageOps,
    UnidentifiedImageError,
)


FLAP_UPLOAD_API = "https://funcs.flap.sh/api/upload"
MAX_DOWNLOAD_BYTES = 12 * 1024 * 1024
IMAGE_SIZE = 1024


class MetadataError(RuntimeError):
    pass


@dataclass(frozen=True)
class PreparedImage:
    data: bytes
    filename: str = "image.png"
    content_type: str = "image/png"


def _font(size: int) -> ImageFont.ImageFont:
    candidates = (
        Path("C:/Windows/Fonts/arialbd.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc"),
    )
    for candidate in candidates:
        if candidate.is_file():
            return ImageFont.truetype(str(candidate), size=size)
    return ImageFont.load_default(size=size)


def _fit_text(
    draw: ImageDraw.ImageDraw, text: str, max_width: int, start: int
) -> ImageFont.ImageFont:
    size = start
    while size >= 28:
        font = _font(size)
        bounds = draw.textbbox((0, 0), text, font=font)
        if bounds[2] - bounds[0] <= max_width:
            return font
        size -= 4
    return _font(28)


class ImagePreparer:
    def __init__(self, timeout: int = 15, max_bytes: int = MAX_DOWNLOAD_BYTES) -> None:
        self.timeout = timeout
        self.max_bytes = max_bytes

    def _download(self, url: str) -> bytes:
        request = Request(
            url,
            headers={
                "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*",
                "User-Agent": "Mozilla/5.0 HotspotRadar/1.0",
            },
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = response.read(self.max_bytes + 1)
        except (HTTPError, URLError, TimeoutError) as exc:
            raise MetadataError(f"source image download failed: {exc}") from exc
        if len(payload) > self.max_bytes:
            raise MetadataError("source image exceeds the configured size limit")
        if not payload:
            raise MetadataError("source image is empty")
        return payload

    @staticmethod
    def _fallback(name: str, symbol: str, seed: bytes) -> Image.Image:
        colors = (
            ((244, 239, 228), (25, 26, 28)),
            ((225, 240, 235), (13, 59, 54)),
            ((240, 232, 242), (54, 28, 58)),
            ((234, 239, 246), (25, 46, 72)),
        )
        background, foreground = colors[seed[0] % len(colors)]
        image = Image.new("RGB", (IMAGE_SIZE, IMAGE_SIZE), background)
        draw = ImageDraw.Draw(image)
        display = (symbol or name or "MEME").upper()[:16]
        font = _fit_text(draw, display, IMAGE_SIZE - 128, 150)
        bounds = draw.textbbox((0, 0), display, font=font)
        x = (IMAGE_SIZE - (bounds[2] - bounds[0])) // 2
        y = (IMAGE_SIZE - (bounds[3] - bounds[1])) // 2
        draw.rectangle(
            (52, 52, IMAGE_SIZE - 52, IMAGE_SIZE - 52), outline=foreground, width=10
        )
        draw.text((x, y), display, fill=foreground, font=font)
        return image

    @staticmethod
    def _variant(
        image: Image.Image, proposal: dict[str, Any], seed: bytes
    ) -> Image.Image:
        variant_index = int(proposal.get("variant_index", 1))
        centering = (
            0.44 + (seed[1] / 255.0) * 0.12,
            0.44 + (seed[2] / 255.0) * 0.12,
        )
        image = ImageOps.fit(
            ImageOps.exif_transpose(image).convert("RGB"),
            (IMAGE_SIZE, IMAGE_SIZE),
            method=Image.Resampling.LANCZOS,
            centering=centering,
        )
        if variant_index > 1:
            if variant_index % 2 == 0:
                image = ImageOps.mirror(image)
            image = ImageEnhance.Color(image).enhance(0.92 + (seed[3] / 255.0) * 0.24)
            image = ImageEnhance.Contrast(image).enhance(
                0.96 + (seed[4] / 255.0) * 0.16
            )
            border = (seed[5], seed[6], seed[7])
            image = ImageOps.expand(image, border=12, fill=border).resize(
                (IMAGE_SIZE, IMAGE_SIZE), Image.Resampling.LANCZOS
            )
        return image

    def prepare(self, proposal: dict[str, Any]) -> PreparedImage:
        seed = hashlib.sha256(
            str(
                proposal.get("variant_id")
                or proposal.get("candidate_id")
                or time.time_ns()
            ).encode("utf-8")
        ).digest()
        urls = list(
            dict.fromkeys(
                str(value)
                for value in (
                    proposal.get("selected_image_url", ""),
                    *(proposal.get("image_candidates") or []),
                )
                if str(value).startswith(("https://", "http://"))
            )
        )
        image: Image.Image | None = None
        errors: list[str] = []
        for url in urls[:3]:
            try:
                image = Image.open(io.BytesIO(self._download(url)))
                image.load()
                break
            except (MetadataError, UnidentifiedImageError, OSError) as exc:
                errors.append(str(exc))
        if image is None:
            image = self._fallback(
                str(proposal.get("name", "Meme")),
                str(proposal.get("symbol", "MEME")),
                seed,
            )
        image = self._variant(image, proposal, seed)
        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        payload = output.getvalue()
        if not payload:
            raise MetadataError("prepared image is empty")
        return PreparedImage(payload)


def _multipart(fields: dict[str, str], file: PreparedImage) -> tuple[bytes, str]:
    boundary = f"----HotspotRadar{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.extend(
            (
                f"--{boundary}\r\n".encode("ascii"),
                f'Content-Disposition: form-data; name="{name}"\r\n'.encode("ascii"),
                b"Content-Type: application/json; charset=utf-8\r\n\r\n",
                value.encode("utf-8"),
                b"\r\n",
            )
        )
    chunks.extend(
        (
            f"--{boundary}\r\n".encode("ascii"),
            f'Content-Disposition: form-data; name="0"; filename="{file.filename}"\r\n'.encode(
                "ascii"
            ),
            f"Content-Type: {file.content_type}\r\n\r\n".encode("ascii"),
            file.data,
            b"\r\n",
            f"--{boundary}--\r\n".encode("ascii"),
        )
    )
    return b"".join(chunks), boundary


class FlapMetadataClient:
    def __init__(self, endpoint: str = FLAP_UPLOAD_API, timeout: int = 25) -> None:
        self.endpoint = endpoint
        self.timeout = timeout

    def upload(
        self, proposal: dict[str, Any], image: PreparedImage, creator: str
    ) -> str:
        source_urls = [
            str(value) for value in proposal.get("source_urls", []) if str(value)
        ]
        source_url = source_urls[0] if source_urls else ""
        operations = {
            "query": (
                "mutation Create($file: Upload!, $meta: MetadataInput!) { "
                "create(file: $file, meta: $meta) }"
            ),
            "variables": {
                "file": None,
                "meta": {
                    "website": source_url or None,
                    "twitter": source_url or None,
                    "telegram": None,
                    "description": str(
                        proposal.get("description") or proposal.get("name") or ""
                    )[:500],
                    "creator": creator,
                },
            },
        }
        payload, boundary = _multipart(
            {
                "operations": json.dumps(
                    operations, ensure_ascii=False, separators=(",", ":")
                ),
                "map": json.dumps({"0": ["variables.file"]}, separators=(",", ":")),
            },
            image,
        )
        request = Request(
            self.endpoint,
            data=payload,
            method="POST",
            headers={
                "Accept": "application/json",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": "HotspotRadar/1.0",
            },
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise MetadataError(f"Flap metadata upload failed: {exc}") from exc
        if result.get("errors"):
            raise MetadataError(f"Flap metadata upload rejected: {result['errors']}")
        cid = result.get("data", {}).get("create")
        if not isinstance(cid, str) or not cid.strip():
            raise MetadataError("Flap metadata upload returned no CID")
        return cid.strip()
