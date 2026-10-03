import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from run_hotspot import load_env_file


class LocalEnvTests(unittest.TestCase):
    def test_loads_valid_keys_without_overriding_process_environment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / "hotspot.env"
            env_path.write_text(
                "# local credentials\n"
                "HOTSPOT_TEST_ALPHA=from-file\n"
                "HOTSPOT_TEST_EXISTING=from-file\n"
                "9INVALID=value\n"
                "INVALID-KEY=value\n",
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {"HOTSPOT_TEST_EXISTING": "from-process"},
                clear=False,
            ):
                os.environ.pop("HOTSPOT_TEST_ALPHA", None)
                load_env_file(env_path)
                self.assertEqual(os.environ["HOTSPOT_TEST_ALPHA"], "from-file")
                self.assertEqual(os.environ["HOTSPOT_TEST_EXISTING"], "from-process")
                self.assertNotIn("9INVALID", os.environ)
                self.assertNotIn("INVALID-KEY", os.environ)
                os.environ.pop("HOTSPOT_TEST_ALPHA", None)

    def test_missing_file_is_ignored(self) -> None:
        load_env_file("does-not-exist.env")


if __name__ == "__main__":
    unittest.main()
