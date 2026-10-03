from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from virtuals_radar.config import load_settings


class ConfigCompatibilityTests(unittest.TestCase):
    def test_legacy_fifteen_minute_key_cannot_override_five_minute_window(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(
                json.dumps({"thresholds": {"history_minutes": 15}}),
                encoding="utf-8",
            )
            settings = load_settings(path)
            self.assertEqual(settings.thresholds.holder_history_minutes, 5)
            self.assertFalse(hasattr(settings.thresholds, "history_minutes"))


if __name__ == "__main__":
    unittest.main()
