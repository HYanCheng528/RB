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

from .nft_mint import NftMintError
from .service import HotspotService, MasterSwitchError
from .sniper import SniperError
from .wallet_lifecycle import WalletLifecycleError
from .wallets import WalletPoolError


STATIC_DIR = Path(__file__).with_name("static")
AUTOMATION_RE = re.compile(r"^/api/automation/(start|stop)$")
MASTER_RE = re.compile(r"^/api/master/(start|stop)$")
WALLET_SWEEP_RE = re.compile(r"^/api/wallet-groups/(group-[0-9]{4})/sweep$")
WALLET_REFRESH_RE = re.compile(r"^/api/wallet-groups/(group-[0-9]{4})/refresh$")
ACTIVE_WALLET_FUND_PATH = "/api/wallet-groups/active/fund"
LAUNCH_PLATFORM_PATH = "/api/launch-platform"
SNIPER_CONTROL_RE = re.compile(r"^/api/sniper/(start|stop|preheat)$")
NFT_MINT_CONTROL_RE = re.compile(r"^/api/mint/(preview|arm|disarm)$")
LAUNCH_RADAR_PROJECT_RE = re.compile(
    r"^/api/launch-radar/projects/([A-Za-z0-9._:-]{1,128})/"
    r"(prepare|ignore)$"
)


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
            if path in {"/sniper", "/sniper/"}:
                relative = "sniper.html"
            elif path in {"/mint", "/mint/"}:
                relative = "mint.html"
            elif path in {"/radar", "/radar/"}:
                relative = "launch-radar.html"
            else:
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
            if parsed.path == "/api/sniper/status":
                self._send_json(service.sniper_status())
                return
            if parsed.path == "/api/mint/status":
                self._send_json(service.nft_mint_status())
                return
            if parsed.path == "/api/launch-radar":
                state = query.get("state", [""])[0] or None
                try:
                    limit = min(
                        500,
                        max(1, int(query.get("limit", [100])[0])),
                    )
                    result = service.launch_radar_status(state, limit)
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 400)
                    return
                self._send_json({"ok": True, **result})
                return
            self._send_static(parsed.path)

        def _read_json_object(self, *, max_bytes: int = 16_384) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError as exc:
                raise ValueError("invalid Content-Length") from exc
            if length < 0 or length > max_bytes:
                raise ValueError(f"request body exceeds {max_bytes} bytes")
            if length == 0:
                return {}
            try:
                value = json.loads(self.rfile.read(length))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ValueError("request body must be a JSON object") from exc
            if not isinstance(value, dict):
                raise ValueError("request body must be a JSON object")
            return value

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
            launch_radar_match = LAUNCH_RADAR_PROJECT_RE.fullmatch(
                parsed.path
            )
            if launch_radar_match:
                project_id, action = launch_radar_match.groups()
                try:
                    project = (
                        service.prepare_launch_project(project_id)
                        if action == "prepare"
                        else service.ignore_launch_project(project_id)
                    )
                except KeyError as exc:
                    self._send_json(
                        {
                            "ok": False,
                            "error": str(exc.args[0] if exc.args else exc),
                        },
                        404,
                    )
                    return
                except ValueError as exc:
                    self._send_json(
                        {"ok": False, "error": str(exc)},
                        400,
                    )
                    return
                self._send_json(
                    {
                        "ok": True,
                        "action": action,
                        "project": project,
                        "preparation_only": action == "prepare",
                        "trading_armed": False,
                    }
                )
                return
            if parsed.path == LAUNCH_PLATFORM_PATH:
                try:
                    body = self._read_json_object()
                    platform = service.set_launch_platform(
                        str(body.get("platform", ""))
                    )
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 400)
                    return
                except MasterSwitchError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 409)
                    return
                self._send_json(
                    {
                        "ok": True,
                        "launch_platform": platform,
                        "publisher": service.publisher.state(),
                    }
                )
                return
            sniper_control = SNIPER_CONTROL_RE.fullmatch(parsed.path)
            if sniper_control:
                action = sniper_control.group(1)
                try:
                    if action == "start":
                        service.start_sniper()
                    elif action == "stop":
                        service.stop_sniper()
                    else:
                        service.preheat_sniper()
                except (SniperError, WalletPoolError, ValueError) as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 409)
                    return
                self._send_json({"ok": True, **service.sniper_status()})
                return
            mint_control = NFT_MINT_CONTROL_RE.fullmatch(parsed.path)
            if mint_control:
                action = mint_control.group(1)
                try:
                    body = self._read_json_object()
                    if action == "preview":
                        raw_projects = body.get("projects")
                        if raw_projects is not None:
                            if not isinstance(raw_projects, list):
                                raise ValueError(
                                    "projects must be an array"
                                )
                            result = service.preview_nft_mint_portfolio(
                                raw_projects,
                                body.get("gas_limit"),
                                body.get("gas_price_multiplier"),
                            )
                        else:
                            raw_slots = body.get("wallet_slots")
                            if not isinstance(raw_slots, list) or not all(
                                isinstance(item, str) for item in raw_slots
                            ):
                                raise ValueError(
                                    "wallet_slots must be an array of "
                                    "wallet slot names"
                                )
                            result = service.preview_nft_mint(
                                [str(item).strip() for item in raw_slots],
                                int(body.get("quantity_per_wallet", 0)),
                                body.get("gas_limit"),
                                body.get("gas_price_multiplier"),
                            )
                    elif action == "arm":
                        result = service.arm_nft_mint(
                            str(body.get("plan_digest", "")).strip(),
                            str(body.get("confirmation", "")).strip(),
                        )
                    else:
                        result = service.disarm_nft_mint()
                except (TypeError, ValueError) as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 400)
                    return
                except (NftMintError, WalletPoolError) as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 409)
                    return
                self._send_json({"ok": True, **result})
                return
            if parsed.path == "/api/sniper/buy":
                try:
                    body = self._read_json_object()
                    token_address = str(body.get("token_address", "")).strip()
                    order = service.submit_sniper_buy(token_address)
                except ValueError as exc:
                    self._send_json({"accepted": False, "error": str(exc)}, 400)
                    return
                except (SniperError, WalletPoolError) as exc:
                    self._send_json({"accepted": False, "error": str(exc)}, 409)
                    return
                self._send_json(
                    {
                        "accepted": True,
                        "order": order,
                        **service.sniper_status(),
                    },
                    202,
                )
                return
            if parsed.path == "/api/sniper/profile":
                try:
                    body = self._read_json_object()
                    profile_id = str(body.get("profile_id", "")).strip()
                    service.select_sniper_profile(profile_id)
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 400)
                    return
                except (SniperError, WalletPoolError) as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 409)
                    return
                self._send_json({"ok": True, **service.sniper_status()})
                return
            if parsed.path == "/api/sniper/noxa/factory":
                try:
                    body = self._read_json_object()
                    address = str(body.get("address", "")).strip()
                    confirmed = body.get("confirmed")
                    if not isinstance(confirmed, bool):
                        raise ValueError("confirmed must be a boolean")
                    service.confirm_noxa_factory(
                        address,
                        confirmed=confirmed,
                    )
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 400)
                    return
                except (SniperError, WalletPoolError) as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 409)
                    return
                self._send_json({"ok": True, **service.sniper_status()})
                return
            if parsed.path == "/api/sniper/noxa/execute":
                try:
                    body = self._read_json_object()
                    token_address = str(body.get("token_address", "")).strip()
                    order = service.submit_noxa_candidate(token_address)
                except ValueError as exc:
                    self._send_json({"accepted": False, "error": str(exc)}, 400)
                    return
                except (SniperError, WalletPoolError) as exc:
                    self._send_json({"accepted": False, "error": str(exc)}, 409)
                    return
                self._send_json(
                    {
                        "accepted": True,
                        "order": order,
                        **service.sniper_status(),
                    },
                    202,
                )
                return
            if parsed.path == "/api/sniper/settings":
                try:
                    body = self._read_json_object()
                    service.update_sniper_settings(
                        amount_in_raw=int(str(body.get("amount_in_raw", ""))),
                        min_amount_out_raw=int(
                            str(body.get("min_amount_out_raw", ""))
                        ),
                        session_spend_limit_raw=int(
                            str(body.get("session_spend_limit_raw", ""))
                        ),
                    )
                except (ValueError, TypeError) as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 400)
                    return
                except SniperError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 409)
                    return
                self._send_json({"ok": True, **service.sniper_status()})
                return
            if parsed.path == "/api/wallet-groups/refresh":
                self._send_json(
                    {"accepted": service.refresh_wallet_balances()},
                    202,
                )
                return
            if parsed.path == ACTIVE_WALLET_FUND_PATH:
                try:
                    result = service.fund_active_wallet_group()
                except WalletLifecycleError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 409)
                    return
                self._send_json({"ok": True, **result})
                return
            wallet_refresh_match = WALLET_REFRESH_RE.match(parsed.path)
            if wallet_refresh_match:
                try:
                    accepted = service.refresh_wallet_balances(
                        wallet_refresh_match.group(1)
                    )
                except (WalletLifecycleError, WalletPoolError) as exc:
                    self._send_json({"accepted": False, "error": str(exc)}, 409)
                    return
                self._send_json({"accepted": accepted}, 202)
                return
            sweep_match = WALLET_SWEEP_RE.match(parsed.path)
            if sweep_match:
                try:
                    result = service.sweep_wallet_group(sweep_match.group(1))
                except (WalletLifecycleError, WalletPoolError) as exc:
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
