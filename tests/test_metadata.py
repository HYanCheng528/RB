from __future__ import annotations

import io
import unittest

from PIL import Image

from hotspot_radar.metadata import (
    MAX_ANIMATION_SOURCE_BYTES,
    ImagePreparer,
    PreparedImage,
)


class MetadataImageTests(unittest.TestCase):
    def test_fallback_is_square_png(self):
        prepared = ImagePreparer().prepare(
            {
                "candidate_id": "cat-1",
                "variant_id": "cat-1:1",
                "variant_index": 1,
                "name": "Internet Cat",
                "symbol": "CAT",
            }
        )
        image = Image.open(io.BytesIO(prepared.data))
        self.assertEqual(image.format, "PNG")
        self.assertEqual(image.size, (1024, 1024))

    def test_visual_variants_are_deterministic_and_different(self):
        preparer = ImagePreparer()
        first = preparer.prepare(
            {
                "candidate_id": "cat-2",
                "variant_id": "cat-2:1",
                "variant_index": 1,
                "name": "Cat",
                "symbol": "CAT",
            }
        ).data
        second = preparer.prepare(
            {
                "candidate_id": "cat-2",
                "variant_id": "cat-2:2",
                "variant_index": 2,
                "name": "Cat",
                "symbol": "CAT",
            }
        ).data
        repeated = preparer.prepare(
            {
                "candidate_id": "cat-2",
                "variant_id": "cat-2:2",
                "variant_index": 2,
                "name": "Cat",
                "symbol": "CAT",
            }
        ).data
        self.assertNotEqual(first, second)
        self.assertEqual(second, repeated)

    def test_existing_animated_gif_keeps_multiple_frames(self):
        frames = [
            Image.new("RGB", (32, 32), color)
            for color in ((255, 0, 0), (0, 255, 0), (0, 0, 255))
        ]
        source = io.BytesIO()
        frames[0].save(
            source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=80,
            loop=0,
        )

        class FixturePreparer(ImagePreparer):
            def _download(self, *_args, **_kwargs):
                return source.getvalue()

        prepared = FixturePreparer().prepare(
            {
                "candidate_id": "gif-1",
                "variant_id": "gif-1:2",
                "variant_index": 2,
                "name": "Dancing Cat",
                "symbol": "DCAT",
                "selected_media_type": "animated_gif",
                "selected_media_url": "https://video.twimg.com/source.gif",
            }
        )
        image = Image.open(io.BytesIO(prepared.data))
        self.assertEqual(prepared.content_type, "image/gif")
        self.assertEqual(prepared.filename, "image.gif")
        self.assertTrue(image.is_animated)
        self.assertGreaterEqual(image.n_frames, 2)

    def test_x_mp4_is_bounded_then_converted_from_a_local_file(self):
        calls = []

        class FixturePreparer(ImagePreparer):
            def _download(self, url, **kwargs):
                calls.append((url, kwargs))
                return b"fixture-mp4"

            def _gif_from_video(self, payload, proposal):
                self.assert_payload = payload
                return PreparedImage(
                    b"GIF89a",
                    filename="image.gif",
                    content_type="image/gif",
                )

        preparer = FixturePreparer()
        prepared = preparer.prepare(
            {
                "candidate_id": "video-1",
                "variant_id": "video-1:2",
                "variant_index": 2,
                "name": "Reaction Video",
                "symbol": "REACTION",
                "selected_media_type": "video",
                "selected_media_url": "https://video.twimg.com/source.mp4?tag=12",
            }
        )
        self.assertEqual(prepared.content_type, "image/gif")
        self.assertEqual(preparer.assert_payload, b"fixture-mp4")
        self.assertEqual(calls[0][1]["max_bytes"], MAX_ANIMATION_SOURCE_BYTES)


if __name__ == "__main__":
    unittest.main()
