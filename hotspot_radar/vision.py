from __future__ import annotations

import io
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from PIL import Image, ImageOps, UnidentifiedImageError


ASSET_DIR = Path(__file__).with_name("assets")
MODEL_PATH = ASSET_DIR / "mobilenetv2-12-int8.onnx"
SYNSET_PATH = ASSET_DIR / "imagenet-synset.txt"
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_VIDEO_BYTES = 24 * 1024 * 1024
CAT_CLASS_SLICE = slice(281, 286)
ANIMAL_CLASS_SLICE = slice(0, 398)
IMAGE_HOSTS = {"pbs.twimg.com"}
VIDEO_HOSTS = {"video.twimg.com"}
UNUSABLE_SUBJECTS = {
    "book jacket",
    "comic book",
    "computer keyboard",
    "desktop computer",
    "envelope",
    "menu",
    "monitor",
    "notebook",
    "packet",
    "screen",
    "television",
    "web site",
}


@dataclass(frozen=True)
class VisualInspection:
    category: str = ""
    subject: str = ""
    subject_confidence: float = 0.0
    ocr_text: str = ""
    fingerprint: str = ""
    visual_style: str = ""
    meme_treatment: bool = False
    ordinary_photo: bool = False


def perceptual_hash(image: Image.Image) -> str:
    """Return a compact pHash that stays stable across common recompression."""
    import numpy as np

    pixels = np.asarray(
        ImageOps.grayscale(ImageOps.exif_transpose(image)).resize(
            (32, 32), Image.Resampling.LANCZOS
        ),
        dtype=np.float32,
    )
    positions = np.arange(32, dtype=np.float32)[:, None]
    frequencies = np.arange(8, dtype=np.float32)[None, :]
    basis = np.cos((np.pi / 32.0) * (positions + 0.5) * frequencies)
    low_frequency = basis.T @ pixels @ basis
    median = float(np.median(low_frequency.reshape(-1)[1:]))
    bits = (low_frequency >= median).reshape(-1)
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    return f"{value:016x}"


def _fingerprint_parts(value: str) -> tuple[int, ...]:
    raw = str(value or "").strip().lower()
    if raw.startswith("phash:"):
        raw = raw[6:]
    result: list[int] = []
    for part in raw.split("."):
        if not re.fullmatch(r"[0-9a-f]{16}", part):
            continue
        result.append(int(part, 16))
    return tuple(result)


def fingerprints_similar(left: str, right: str, max_distance: int = 10) -> bool:
    """Compare static or sampled-motion pHashes by their nearest frame."""
    left_parts = _fingerprint_parts(left)
    right_parts = _fingerprint_parts(right)
    if not left_parts or not right_parts:
        return False
    return min(
        (first ^ second).bit_count()
        for first in left_parts
        for second in right_parts
    ) <= max_distance


class VisualAnimalDetector:
    """Inspect X media without turning visual uncertainty into a launch decision."""

    def __init__(
        self,
        model_path: str | Path = MODEL_PATH,
        *,
        synset_path: str | Path = SYNSET_PATH,
        timeout: float = 3.0,
        threshold: float = 0.55,
        animal_threshold: float = 0.42,
        subject_threshold: float = 0.28,
    ) -> None:
        self.model_path = Path(model_path)
        self.synset_path = Path(synset_path)
        self.timeout = timeout
        self.threshold = threshold
        self.animal_threshold = animal_threshold
        self.subject_threshold = subject_threshold
        self.last_error = ""
        self._session = None
        self._lock = threading.Lock()

    def _load_session(self):
        if self._session is not None:
            return self._session
        with self._lock:
            if self._session is not None:
                return self._session
            if not self.model_path.is_file():
                raise FileNotFoundError(self.model_path)
            import onnxruntime as ort

            self._session = ort.InferenceSession(
                str(self.model_path),
                providers=["CPUExecutionProvider"],
            )
            return self._session

    @lru_cache(maxsize=1)
    def _labels(self) -> tuple[str, ...]:
        if not self.synset_path.is_file():
            return ()
        value = self.synset_path.read_text(encoding="utf-8", errors="replace")
        lines = [line.strip() for line in value.splitlines() if line.strip()]
        if len(lines) < 900:
            lines = [
                match.group(1).strip()
                for match in re.finditer(
                    r"n\d{8}\s+(.+?)(?=\s+n\d{8}\s+|$)", value
                )
            ]
        return tuple(re.sub(r"^n\d{8}\s+", "", line) for line in lines)

    @staticmethod
    def _subject_name(label: str) -> str:
        value = re.sub(r"\([^)]*\)", "", label.split(",", 1)[0])
        value = re.sub(r"[_\s]+", " ", value).strip(" .,-").lower()
        if not value or value in UNUSABLE_SUBJECTS or len(value.split()) > 4:
            return ""
        return " ".join(word.capitalize() for word in value.split())[:48]

    def _download(
        self,
        url: str,
        *,
        allowed_hosts: set[str],
        max_bytes: int,
        accept: str,
    ) -> bytes:
        if not url.startswith(("https://", "http://")):
            raise ValueError("visual source URL must use HTTP")
        if (urlparse(url).hostname or "").lower() not in allowed_hosts:
            raise ValueError("visual classifier only accepts X media CDN URLs")
        request = Request(
            url,
            headers={
                "Accept": accept,
                "User-Agent": "Mozilla/5.0 HotspotRadar/1.0",
            },
        )
        with urlopen(request, timeout=self.timeout) as response:
            payload = response.read(max_bytes + 1)
        if not payload or len(payload) > max_bytes:
            raise ValueError("visual source is empty or too large")
        return payload

    @staticmethod
    def _image_frames(payload: bytes) -> tuple[Image.Image, ...]:
        image = Image.open(io.BytesIO(payload))
        frame_count = max(1, int(getattr(image, "n_frames", 1) or 1))
        indexes = tuple(dict.fromkeys((0, frame_count // 2, frame_count - 1)))
        frames: list[Image.Image] = []
        for index in indexes:
            image.seek(index)
            frames.append(image.convert("RGB").copy())
        return tuple(frames)

    @staticmethod
    def _video_frames(
        payload: bytes,
        duration_ms: int,
    ) -> tuple[Image.Image, ...]:
        try:
            from imageio_ffmpeg import get_ffmpeg_exe
        except ImportError:
            return ()
        with tempfile.TemporaryDirectory(prefix="hotspot-vision-") as directory:
            root = Path(directory)
            source = root / "source.mp4"
            target = root / "frame-%02d.jpg"
            source.write_bytes(payload)
            window_seconds = min(
                12.0,
                max(3.0, float(duration_ms or 3_000) / 1_000.0),
            )
            sample_rate = 3.0 / window_seconds
            subprocess.run(
                [
                    get_ffmpeg_exe(),
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(source),
                    "-t",
                    f"{window_seconds:.3f}",
                    "-vf",
                    f"fps={sample_rate:.6f},scale=512:-2",
                    "-frames:v",
                    "3",
                    str(target),
                ],
                check=True,
                capture_output=True,
                timeout=12,
            )
            frames: list[Image.Image] = []
            for path in sorted(root.glob("frame-*.jpg")):
                with Image.open(path) as image:
                    frames.append(image.convert("RGB").copy())
            return tuple(frames)

    @staticmethod
    def _crops(image: Image.Image):
        import numpy as np

        image = image.convert("RGB")
        width, height = image.size
        shortest = min(width, height)
        boxes: list[tuple[int, int, int, int]] = []
        for fraction in (1.0, 0.72, 0.55):
            size = max(32, int(shortest * fraction))
            x_positions = (0, (width - size) // 2, width - size)
            y_positions = (0, (height - size) // 2, height - size)
            for left in x_positions:
                for top in y_positions:
                    box = (left, top, left + size, top + size)
                    if box not in boxes:
                        boxes.append(box)

        mean = np.asarray((0.485, 0.456, 0.406), dtype=np.float32)[:, None, None]
        std = np.asarray((0.229, 0.224, 0.225), dtype=np.float32)[:, None, None]
        batch = []
        for box in boxes:
            crop = image.crop(box).resize((224, 224), Image.Resampling.BILINEAR)
            value = np.asarray(crop, dtype=np.float32).transpose(2, 0, 1) / 255.0
            batch.append((value - mean) / std)
        return np.stack(batch)

    def _analyze_frames(
        self, frames: tuple[Image.Image, ...]
    ) -> tuple[str, str, float]:
        import numpy as np

        if not frames:
            return "", "", 0.0
        batch = np.concatenate([self._crops(frame) for frame in frames], axis=0)
        scores = self._load_session().run(None, {"input": batch})[0]
        scores = scores - scores.max(axis=1, keepdims=True)
        probabilities = np.exp(scores)
        probabilities /= probabilities.sum(axis=1, keepdims=True)
        cat_confidence = probabilities[:, CAT_CLASS_SLICE].sum(axis=1).max()
        animal_confidence = probabilities[:, ANIMAL_CLASS_SLICE].max()
        category = (
            "cat"
            if cat_confidence >= self.threshold
            else "animal" if animal_confidence >= self.animal_threshold else ""
        )
        class_scores = probabilities.max(axis=0)
        subject_index = int(class_scores.argmax())
        subject_confidence = float(class_scores[subject_index])
        labels = self._labels()
        subject = ""
        if subject_confidence >= self.subject_threshold and subject_index < len(labels):
            subject = self._subject_name(labels[subject_index])
        return category, subject, subject_confidence

    def _classify_frames(self, frames: tuple[Image.Image, ...]) -> str:
        return self._analyze_frames(frames)[0]

    @staticmethod
    @lru_cache(maxsize=1)
    def _tesseract_path() -> str:
        return str(shutil.which("tesseract") or "")

    @classmethod
    def _ocr_frame(cls, image: Image.Image) -> str:
        executable = cls._tesseract_path()
        if not executable:
            return ""
        prepared = ImageOps.autocontrast(ImageOps.grayscale(image))
        if prepared.width < 1_000:
            scale = min(3, max(1, 1_000 // max(1, prepared.width)))
            if scale > 1:
                prepared = prepared.resize(
                    (prepared.width * scale, prepared.height * scale),
                    Image.Resampling.LANCZOS,
                )
        payload = io.BytesIO()
        prepared.save(payload, format="PNG")
        result = subprocess.run(
            [executable, "stdin", "stdout", "--psm", "11"],
            input=payload.getvalue(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        if result.returncode:
            return ""
        lines = []
        for line in result.stdout.decode("utf-8", errors="replace").splitlines():
            value = re.sub(r"\s+", " ", line).strip(" |_-\t")
            if len(value) >= 2 and value not in lines:
                lines.append(value)
        return " | ".join(lines)[:280]

    @classmethod
    def _ocr_frames(cls, frames: tuple[Image.Image, ...]) -> str:
        values: list[str] = []
        for frame in frames[:3]:
            try:
                text = cls._ocr_frame(frame)
            except (OSError, subprocess.SubprocessError):
                text = ""
            for value in text.split(" | "):
                if value and value not in values:
                    values.append(value)
        return " | ".join(values)[:280]

    @staticmethod
    def _fingerprint_frames(frames: tuple[Image.Image, ...]) -> str:
        values = tuple(dict.fromkeys(perceptual_hash(frame) for frame in frames[:3]))
        return f"phash:{'.'.join(values)}" if values else ""

    @staticmethod
    def _meaningful_overlay_text(value: str) -> bool:
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        if not text:
            return False
        if re.search(r"(?<!\w)[#$@][A-Za-z0-9][A-Za-z0-9_'-]+", text):
            return True
        words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]+", text)
        if len(words) >= 2:
            return True
        return bool(words and len(re.sub(r"[^A-Za-z0-9]", "", words[0])) >= 4)

    @staticmethod
    def _visual_style(
        frames: tuple[Image.Image, ...],
        ocr_text: str,
    ) -> tuple[str, bool, bool]:
        """Conservatively separate meme graphics from ordinary photography."""
        import numpy as np

        if not frames:
            return "", False, False
        if VisualAnimalDetector._meaningful_overlay_text(ocr_text):
            return "text_overlay", True, False

        flat_ratios: list[float] = []
        color_counts: list[int] = []
        skin_ratios: list[float] = []
        for frame in frames[:3]:
            image = ImageOps.exif_transpose(frame).convert("RGB").resize(
                (160, 160), Image.Resampling.BILINEAR
            )
            pixels = np.asarray(image, dtype=np.int16)
            horizontal = np.abs(pixels[:, 1:] - pixels[:, :-1]).max(axis=2)
            vertical = np.abs(pixels[1:] - pixels[:-1]).max(axis=2)
            flat = (horizontal[:159, :] < 5) & (vertical[:, :159] < 5)
            flat_ratios.append(float(flat.mean()))

            quantized = (pixels // 16).reshape(-1, 3)
            color_counts.append(int(np.unique(quantized, axis=0).shape[0]))

            ycbcr = np.asarray(image.convert("YCbCr"), dtype=np.int16)
            cb = ycbcr[:, :, 1]
            cr = ycbcr[:, :, 2]
            skin = (cb >= 77) & (cb <= 127) & (cr >= 133) & (cr <= 173)
            skin_ratios.append(float(skin.mean()))

        flat_ratio = max(flat_ratios, default=0.0)
        color_count = min(color_counts, default=4_096)
        skin_ratio = max(skin_ratios, default=0.0)
        strongly_graphic = color_count <= 90 or flat_ratio >= 0.72
        graphic = strongly_graphic or (
            flat_ratio >= 0.50
            and color_count <= 220
            and skin_ratio < 0.018
        )
        if graphic:
            return "graphic", True, False
        return "photo", False, True

    @lru_cache(maxsize=512)
    def inspect_media(
        self,
        preview_url: str,
        playback_url: str = "",
        media_type: str = "photo",
        duration_ms: int = 0,
    ) -> VisualInspection:
        errors: list[str] = []
        frames: list[Image.Image] = []
        if preview_url:
            try:
                payload = self._download(
                    preview_url,
                    allowed_hosts=IMAGE_HOSTS,
                    max_bytes=MAX_IMAGE_BYTES,
                    accept="image/avif,image/webp,image/png,image/jpeg,image/gif,image/*",
                )
                frames.extend(self._image_frames(payload))
            except (
                HTTPError,
                URLError,
                TimeoutError,
                OSError,
                ValueError,
                UnidentifiedImageError,
            ) as exc:
                errors.append(str(exc))

        if media_type in {"animated_gif", "video"} and playback_url:
            try:
                payload = self._download(
                    playback_url,
                    allowed_hosts=VIDEO_HOSTS,
                    max_bytes=MAX_VIDEO_BYTES,
                    accept="video/mp4,image/gif,image/*",
                )
                frames.extend(self._video_frames(payload, duration_ms))
            except (
                HTTPError,
                URLError,
                TimeoutError,
                OSError,
                ValueError,
                subprocess.SubprocessError,
            ) as exc:
                errors.append(str(exc))

        category = ""
        subject = ""
        subject_confidence = 0.0
        sampled = tuple(frames[:6])
        if sampled:
            try:
                category, subject, subject_confidence = self._analyze_frames(sampled)
            except (FileNotFoundError, ImportError, OSError, RuntimeError, ValueError) as exc:
                errors.append(str(exc))
        self.last_error = "; ".join(errors)
        ocr_text = self._ocr_frames(sampled)
        visual_style, meme_treatment, ordinary_photo = self._visual_style(
            sampled,
            ocr_text,
        )
        if (
            not sampled
            and media_type == "photo"
            and (urlparse(preview_url).hostname or "").lower() in IMAGE_HOSTS
        ):
            visual_style = "unverified_photo"
            ordinary_photo = True
        return VisualInspection(
            category=category,
            subject=subject,
            subject_confidence=subject_confidence,
            ocr_text=ocr_text,
            fingerprint=self._fingerprint_frames(sampled),
            visual_style=visual_style,
            meme_treatment=meme_treatment,
            ordinary_photo=ordinary_photo,
        )

    def classify_media(
        self,
        preview_url: str,
        playback_url: str = "",
        media_type: str = "photo",
        duration_ms: int = 0,
    ) -> str:
        return self.inspect_media(
            preview_url,
            playback_url,
            media_type,
            duration_ms,
        ).category

    def detects_cat(self, preview_url: str) -> bool:
        return self.classify_media(preview_url) == "cat"


# Keep the old import name for callers and tests outside this repository.
VisualCatDetector = VisualAnimalDetector
