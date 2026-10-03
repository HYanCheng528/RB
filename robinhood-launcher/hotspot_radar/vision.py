from __future__ import annotations

import io
import subprocess
import tempfile
import threading
from functools import lru_cache
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from PIL import Image, UnidentifiedImageError


MODEL_PATH = Path(__file__).with_name("assets") / "mobilenetv2-12-int8.onnx"
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_VIDEO_BYTES = 24 * 1024 * 1024
CAT_CLASS_SLICE = slice(281, 286)
ANIMAL_CLASS_SLICE = slice(0, 398)
IMAGE_HOSTS = {"pbs.twimg.com"}
VIDEO_HOSTS = {"video.twimg.com"}


class VisualAnimalDetector:
    """Classify X media as a domestic cat, another animal, or neither."""

    def __init__(
        self,
        model_path: str | Path = MODEL_PATH,
        *,
        timeout: float = 3.0,
        threshold: float = 0.55,
        animal_threshold: float = 0.42,
    ) -> None:
        self.model_path = Path(model_path)
        self.timeout = timeout
        self.threshold = threshold
        self.animal_threshold = animal_threshold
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

    def _classify_frames(self, frames: tuple[Image.Image, ...]) -> str:
        import numpy as np

        if not frames:
            return ""
        batch = np.concatenate([self._crops(frame) for frame in frames], axis=0)
        scores = self._load_session().run(None, {"input": batch})[0]
        scores = scores - scores.max(axis=1, keepdims=True)
        probabilities = np.exp(scores)
        probabilities /= probabilities.sum(axis=1, keepdims=True)
        cat_confidence = probabilities[:, CAT_CLASS_SLICE].sum(axis=1).max()
        if cat_confidence >= self.threshold:
            return "cat"
        animal_confidence = probabilities[:, ANIMAL_CLASS_SLICE].max()
        if animal_confidence >= self.animal_threshold:
            return "animal"
        return ""

    @lru_cache(maxsize=512)
    def classify_media(
        self,
        preview_url: str,
        playback_url: str = "",
        media_type: str = "photo",
        duration_ms: int = 0,
    ) -> str:
        errors: list[str] = []
        if preview_url:
            try:
                payload = self._download(
                    preview_url,
                    allowed_hosts=IMAGE_HOSTS,
                    max_bytes=MAX_IMAGE_BYTES,
                    accept="image/avif,image/webp,image/png,image/jpeg,image/gif,image/*",
                )
                category = self._classify_frames(self._image_frames(payload))
                if category:
                    self.last_error = ""
                    return category
            except (
                FileNotFoundError,
                HTTPError,
                URLError,
                TimeoutError,
                OSError,
                RuntimeError,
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
                category = self._classify_frames(
                    self._video_frames(payload, duration_ms)
                )
                if category:
                    self.last_error = ""
                    return category
            except (
                FileNotFoundError,
                HTTPError,
                URLError,
                TimeoutError,
                OSError,
                RuntimeError,
                ValueError,
                subprocess.SubprocessError,
            ) as exc:
                errors.append(str(exc))

        self.last_error = "; ".join(errors)
        return ""

    def detects_cat(self, preview_url: str) -> bool:
        return self.classify_media(preview_url) == "cat"


# Keep the old import name for callers and tests outside this repository.
VisualCatDetector = VisualAnimalDetector
