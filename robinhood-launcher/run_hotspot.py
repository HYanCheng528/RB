from __future__ import annotations

import argparse
import json
import os
import sys
import webbrowser
from dataclasses import replace
from pathlib import Path

from hotspot_radar.config import load_hotspot_settings
from hotspot_radar.server import create_server
from hotspot_radar.service import HotspotService


DEMO_FIXTURE = "data/hotspot_demo.json"
LOCAL_ENV_FILE = ".secrets/hotspot.env"


def load_env_file(path: str | Path = LOCAL_ENV_FILE) -> None:
    env_path = Path(path)
    if not env_path.is_file():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not key:
            continue
        if not (key[0].isalpha() or key[0] == "_"):
            continue
        if any(not (character.isalnum() or character == "_") for character in key):
            continue
        os.environ.setdefault(key, value.strip())


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="Robinhood Flap X launch monitor")
    root.add_argument("--config", default="hotspot_config.json")
    root.add_argument("--env-file", default=LOCAL_ENV_FILE)
    root.add_argument("--fixture", help="TikHub-compatible JSON fixture")
    root.add_argument("--demo", action="store_true", help="use rebased demo events")
    sub = root.add_subparsers(dest="command")

    once = sub.add_parser("once", help="collect one cycle and exit")
    once.add_argument("--json", action="store_true")

    serve = sub.add_parser("serve", help="run independent dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8788)
    serve.add_argument("--no-open", action="store_true")
    return root


def main() -> int:
    args = parser().parse_args()
    load_env_file(args.env_file)
    settings = load_hotspot_settings(args.config)
    fixture = DEMO_FIXTURE if args.demo else args.fixture
    if args.demo:
        demo_database = Path("data/hotspot_material_demo.db")
        for candidate in (
            demo_database,
            Path(f"{demo_database}-wal"),
            Path(f"{demo_database}-shm"),
        ):
            candidate.unlink(missing_ok=True)
        settings = replace(settings, database_path=str(demo_database))
    service = HotspotService(
        settings,
        fixture_path=fixture,
        fixture_rebase=bool(args.demo),
    )

    if args.command == "once":
        result = service.run_once()
        payload = {
            "run": result,
            "candidates": service.store.candidates(limit=100),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        service.stop()
        return 0 if result.get("ok") else 1

    host = getattr(args, "host", "127.0.0.1")
    port = getattr(args, "port", 8788)
    server = create_server(service, host, port)
    service.start_background()
    display_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    url = f"http://{display_host}:{port}"
    pid_path = Path(settings.database_path).with_name("hotspot_radar.pid")
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()), encoding="ascii")
    print(f"Robinhood Flap Launcher: {url}", flush=True)
    if not getattr(args, "no_open", False):
        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()
        server.server_close()
        try:
            pid_path.unlink()
        except FileNotFoundError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
