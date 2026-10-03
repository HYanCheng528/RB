from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tempfile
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
    ImageSequence,
    UnidentifiedImageError,
)

from .media_reference import metadata_image_from_bytes, normalize_media_url


FLAP_UPLOAD_API = "https://funcs.flap.sh/api/upload"
MAX_DOWNLOAD_BYTES = 12 * 1024 * 1024
MAX_ANIMATION_SOURCE_BYTES = 24 * 1024 * 1024
IMAGE_SIZE = 1024
DYNAMIC_IMAGE_SIZE = 512


class MetadataError(RuntimeError):
    pass


@dataclass(frozen=True)
class PreparedImage:
    data: bytes
    filename: str = "image.png"
    content_type: str = "image/png"
    resolved_source_url: str = ""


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


def _fit_text(draw: ImageDraw.ImageDraw, text: str, max_width: int, start: int) -> ImageFont.ImageFont:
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

    def _download(
        self,
        url: str,
        *,
        max_bytes: int | None = None,
        accept: str = "image/avif,image/webp,image/png,image/jpeg,image/*",
    ) -> bytes:
        normalized_url = normalize_media_url(url)
        if not normalized_url:
            raise MetadataError("source image URL is invalid")
        limit = max_bytes or self.max_bytes
        request = Request(
            normalized_url,
            headers={
                "Accept": accept,
                "User-Agent": "Mozilla/5.0 HotspotRadar/1.0",
            },
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = response.read(limit + 1)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise MetadataError(f"source image download failed: {exc}") from exc
        if len(payload) > limit:
            raise MetadataError("source image exceeds the configured size limit")
        if not payload:
            raise MetadataError("source image is empty")
        return payload

    def _open_source_image(self, url: str) -> tuple[Image.Image, str]:
        normalized_url = normalize_media_url(url)
        if not normalized_url:
            raise MetadataError("source image URL is invalid")
        payload = self._download(normalized_url)
        try:
            image = Image.open(io.BytesIO(payload))
            image.load()
            return image, normalized_url
        except (UnidentifiedImageError, OSError) as image_error:
            resolved_url = metadata_image_from_bytes(
                payload,
                base_url=normalized_url,
            )
            if not resolved_url or resolved_url == normalized_url:
                raise MetadataError(
                    "source media is neither an image nor image metadata"
                ) from image_error
        try:
            image = Image.open(io.BytesIO(self._download(resolved_url)))
            image.load()
        except (MetadataError, UnidentifiedImageError, OSError) as exc:
            raise MetadataError(f"metadata image download failed: {exc}") from exc
        return image, resolved_url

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
        draw.rectangle((52, 52, IMAGE_SIZE - 52, IMAGE_SIZE - 52), outline=foreground, width=10)
        draw.text((x, y), display, fill=foreground, font=font)
        return image

    @staticmethod
    def _variant(
        image: Image.Image,
        proposal: dict[str, Any],
        seed: bytes,
        size: int = IMAGE_SIZE,
    ) -> Image.Image:
        variant_index = int(proposal.get("variant_index", 1))
        centering = (
            0.44 + (seed[1] / 255.0) * 0.12,
            0.44 + (seed[2] / 255.0) * 0.12,
        )
        image = ImageOps.fit(
            ImageOps.exif_transpose(image).convert("RGB"),
            (size, size),
            method=Image.Resampling.LANCZOS,
            centering=centering,
        )
        if variant_index > 1:
            if variant_index % 2 == 0:
                image = ImageOps.mirror(image)
            image = ImageEnhance.Color(image).enhance(0.92 + (seed[3] / 255.0) * 0.24)
            image = ImageEnhance.Contrast(image).enhance(0.96 + (seed[4] / 255.0) * 0.16)
            border = (seed[5], seed[6], seed[7])
            border_size = max(4, round(size * 12 / IMAGE_SIZE))
            image = ImageOps.expand(image, border=border_size, fill=border).resize(
                (size, size), Image.Resampling.LANCZOS
            )
        return image

    def _gif_from_image(
        self,
        payload: bytes,
        proposal: dict[str, Any],
        seed: bytes,
    ) -> PreparedImage | None:
        image = Image.open(io.BytesIO(payload))
        if not bool(getattr(image, "is_animated", False)):
            return None
        frames: list[Image.Image] = []
        durations: list[int] = []
        elapsed = 0
        for index, frame in enumerate(ImageSequence.Iterator(image)):
            if index >= 80 or elapsed >= 6_000:
                break
            duration = max(40, min(250, int(frame.info.get("duration", 100) or 100)))
            frames.append(
                self._variant(frame.copy(), proposal, seed, DYNAMIC_IMAGE_SIZE)
            )
            durations.append(duration)
            elapsed += duration
        if len(frames) < 2:
            return None
        output = io.BytesIO()
        frames[0].save(
            output,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=durations,
            loop=0,
            optimize=True,
            disposal=2,
        )
        value = output.getvalue()
        if not value or len(value) > self.max_bytes:
            return None
        return PreparedImage(value, filename="image.gif", content_type="image/gif")

    def _gif_from_video(
        self,
        payload: bytes,
        proposal: dict[str, Any],
    ) -> PreparedImage | None:
        with tempfile.TemporaryDirectory(prefix="hotspot-gif-") as directory:
            source = Path(directory) / "source.mp4"
            source.write_bytes(payload)
            return self._render_video_gif(
                str(source),
                Path(directory),
                int(proposal.get("variant_index", 1)),
            )

    def _render_video_gif(
        self,
        source: str,
        directory: Path,
        variant_index: int,
    ) -> PreparedImage | None:
        try:
            from imageio_ffmpeg import get_ffmpeg_exe
        except ImportError:
            return None
        target = directory / "image.gif"
        for size, fps, colors in ((384, 8, 64), (320, 7, 48)):
            filters = (
                f"fps={fps},"
                f"scale={size}:{size}:force_original_aspect_ratio=increase,"
                f"crop={size}:{size}"
            )
            if variant_index > 1 and variant_index % 2 == 0:
                filters += ",hflip"
            filters += (
                f",split[s0][s1];[s0]palettegen=max_colors={colors}[p];"
                "[s1][p]paletteuse=dither=bayer"
            )
            try:
                subprocess.run(
                    [
                        get_ffmpeg_exe(),
                        "-y",
                        "-v",
                        "error",
                        "-rw_timeout",
                        "15000000",
                        "-i",
                        source,
                        "-t",
                        "4",
                        "-filter_complex",
                        filters,
                        "-loop",
                        "0",
                        str(target),
                    ],
                    check=True,
                    capture_output=True,
                    timeout=30,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            value = target.read_bytes() if target.is_file() else b""
            if value and len(value) <= self.max_bytes:
                return PreparedImage(
                    value,
                    filename="image.gif",
                    content_type="image/gif",
                )
        return None

    def _prepare_animation(
        self,
        proposal: dict[str, Any],
        seed: bytes,
    ) -> PreparedImage | None:
        # Keep the first launch on the static preview fast; dynamic treatment is
        # reserved for the already-spaced follow-up versions.
        if int(proposal.get("variant_index", 1)) <= 1:
            return None
        media_type = str(proposal.get("selected_media_type", ""))
        media_url = str(proposal.get("selected_media_url", ""))
        if media_type not in {"animated_gif", "video"} or not media_url.startswith(
            ("https://", "http://")
        ):
            return None
        payload = self._download(
            media_url,
            max_bytes=MAX_ANIMATION_SOURCE_BYTES,
            accept="video/mp4,image/gif,image/*",
        )
        if media_type == "video" or ".mp4" in media_url.lower().split("?", 1)[0]:
            return self._gif_from_video(payload, proposal)
        try:
            prepared = self._gif_from_image(payload, proposal, seed)
        except (UnidentifiedImageError, OSError):
            prepared = None
        return prepared or self._gif_from_video(payload, proposal)

    def prepare(self, proposal: dict[str, Any]) -> PreparedImage:
        seed = hashlib.sha256(
            str(proposal.get("variant_id") or proposal.get("candidate_id") or time.time_ns()).encode("utf-8")
        ).digest()
        try:
            animation = self._prepare_animation(proposal, seed)
        except MetadataError:
            animation = None
        if animation is not None:
            return animation
        urls = list(
            dict.fromkeys(
                str(value)
                for value in (
                    proposal.get("selected_image_url", ""),
                    proposal.get("source_media_url", ""),
                    *(proposal.get("image_candidates") or []),
                )
                if str(value).startswith(("https://", "http://"))
            )
        )
        image: Image.Image | None = None
        resolved_source_url = ""
        errors: list[str] = []
        for url in urls[:3]:
            try:
                image, resolved_source_url = self._open_source_image(url)
                break
            except (MetadataError, UnidentifiedImageError, OSError) as exc:
                errors.append(str(exc))
        if image is None:
            if (
                str(proposal.get("category", "")) == "pons_copy"
                or str(proposal.get("image_strategy", ""))
                == "reuse_source_image"
            ):
                detail = errors[-1] if errors else "source media is missing"
                raise MetadataError(f"Pons source image unavailable: {detail}")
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
        return PreparedImage(payload, resolved_source_url=resolved_source_url)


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
            f'Content-Disposition: form-data; name="0"; filename="{file.filename}"\r\n'.encode("ascii"),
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

    def upload(self, proposal: dict[str, Any], image: PreparedImage, creator: str) -> str:
        source_urls = [str(value) for value in proposal.get("source_urls", []) if str(value)]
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
                    "description": str(proposal.get("description") or proposal.get("name") or "")[:500],
                    "creator": creator,
                },
            },
        }
        payload, boundary = _multipart(
            {
                "operations": json.dumps(operations, ensure_ascii=False, separators=(",", ":")),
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
