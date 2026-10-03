from __future__ import annotations

import json
import mimetypes
import time
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .service import HotspotService, MasterSwitchError
from .wallet_lifecycle import WalletLifecycleError


STATIC_DIR = Path(__file__).with_name("static")
AUTOMATION_RE = re.compile(r"^/api/automation/(start|stop)$")
MASTER_RE = re.compile(r"^/api/master/(start|stop)$")
WALLET_SWEEP_RE = re.compile(r"^/api/wallet-groups/(group-[0-9]{4})/sweep$")


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def handler_for(service: HotspotService) -> type[BaseHTTPRequestHandler]:
    class HotspotHandler(BaseHTTPRequestHandler):
        server_version = "RobinhoodFlapLauncher/0.1"

        def _send_json(self, value: Any, status: int = 200) -> None:
            payload = _json_bytes(value)
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def _send_static(self, path: str) -> None:
            relative = "index.html" if path in {"", "/"} else path.lstrip("/")
            candidate = (STATIC_DIR / relative).resolve()
            static_root = STATIC_DIR.resolve()
            if candidate != static_root and static_root not in candidate.parents:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            if not candidate.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            payload = candidate.read_bytes()
            content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if parsed.path == "/api/health":
                self._send_json({"ok": True})
                return
            if parsed.path == "/api/status":
                self._send_json(
                    {
                        "runtime": service.state(),
                        "settings": service.settings.public_dict(),
                    }
                )
                return
            if parsed.path == "/api/candidates":
                state = query.get("state", [""])[0] or None
                try:
                    limit = min(500, max(1, int(query.get("limit", [200])[0])))
                except ValueError:
                    self._send_json({"error": "invalid limit"}, 400)
                    return
                self._send_json(
                    {
                        "candidates": service.store.candidates(
                            state,
                            limit,
                            since=int(time.time())
                            - service.settings.rules.frontend_retention_hours * 3_600,
                        )
                    }
                )
                return
            if parsed.path == "/api/posts":
                try:
                    limit = min(500, max(1, int(query.get("limit", [200])[0])))
                except ValueError:
                    self._send_json({"error": "invalid limit"}, 400)
                    return
                posts = service.store.recent_posts(0, limit)
                self._send_json({"posts": [post.public_dict() for post in posts]})
                return
            if parsed.path == "/api/outbox":
                self._send_json({"outbox": service.store.outbox()})
                return
            self._send_static(parsed.path)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            origin = self.headers.get("Origin", "").rstrip("/")
            host = self.headers.get("Host", "")
            if origin and origin not in {f"http://{host}", f"https://{host}"}:
                self._send_json({"error": "cross-origin request rejected"}, 403)
                return
            if parsed.path == "/api/refresh":
                accepted = service.trigger()
                self._send_json(
                    {"accepted": accepted},
                    202 if accepted else 409,
                )
                return
            if parsed.path == "/api/wallet-groups/refresh":
                self._send_json(
                    {"accepted": service.refresh_wallet_balances()},
                    202,
                )
                return
            sweep_match = WALLET_SWEEP_RE.match(parsed.path)
            if sweep_match:
                try:
                    result = service.sweep_wallet_group(sweep_match.group(1))
                except WalletLifecycleError as exc:
                    self._send_json({"accepted": False, "error": str(exc)}, 409)
                    return
                self._send_json(result, 202)
                return
            control_match = MASTER_RE.match(parsed.path) or AUTOMATION_RE.match(
                parsed.path
            )
            if control_match:
                try:
                    enabled = service.set_master_enabled(
                        control_match.group(1) == "start"
                    )
                except MasterSwitchError as exc:
                    self._send_json(
                        {"ok": False, "enabled": False, "error": str(exc)},
                        409,
                    )
                    return
                self._send_json(
                    {"ok": True, "enabled": enabled, "master": service.state()["master"]}
                )
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def log_message(self, format: str, *args: Any) -> None:
            if self.path.startswith("/api/") and args and str(args[0]).startswith("4"):
                super().log_message(format, *args)

        def finish(self) -> None:
            try:
                super().finish()
            finally:
                service.store.close()

    return HotspotHandler


def create_server(
    service: HotspotService,
    host: str,
    port: int,
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), handler_for(service))
