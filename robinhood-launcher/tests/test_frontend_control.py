from __future__ import annotations

import unittest
from pathlib import Path

from hotspot_radar.server import AUTOMATION_RE, MASTER_RE


ROOT = Path(__file__).resolve().parents[1]


class FrontendControlContractTests(unittest.TestCase):
    def test_frontend_uses_the_nginx_allowed_automation_route(self) -> None:
        script = (ROOT / "hotspot_radar/static/app.js").read_text(encoding="utf-8")
        self.assertIn("/api/automation/${action}", script)
        self.assertNotIn("fetch(`/api/master/${action}`", script)

    def test_nginx_and_backend_accept_both_control_aliases(self) -> None:
        nginx = (ROOT / "deploy/app.example.invalid.nginx.conf").read_text(
            encoding="utf-8"
        )
        self.assertIn("^/api/(automation|master)/(start|stop)$", nginx)
        self.assertIsNotNone(AUTOMATION_RE.fullmatch("/api/automation/stop"))
        self.assertIsNotNone(MASTER_RE.fullmatch("/api/master/stop"))


if __name__ == "__main__":
    unittest.main()
