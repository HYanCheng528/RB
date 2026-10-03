from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DEFAULT_REGISTRY_PATH = ".secrets/wallets/registry.json"


class WalletPoolError(RuntimeError):
    pass


@dataclass(frozen=True)
class WalletAssignment:
    slot: str
    address: str


class WalletPool:
    """Round-robin address pool. Private keys remain inside encrypted keyfiles."""

    def __init__(self, path: str | Path = DEFAULT_REGISTRY_PATH) -> None:
        self.path = Path(os.getenv("HOTSPOT_WALLET_REGISTRY", str(path)))
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.wallets())

    def _read(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"version": 1, "wallets": []}
        value = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not isinstance(value.get("wallets"), list):
            raise WalletPoolError("wallet registry is invalid")
        return value

    def _write(self, value: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.path)
        os.chmod(self.path, 0o600)

    def wallets(self) -> list[dict[str, Any]]:
        return [
            dict(item)
            for item in self._read().get("wallets", [])
            if isinstance(item, dict)
        ]

    def wallet(self, slot: str) -> dict[str, Any]:
        for item in self.wallets():
            if str(item.get("slot")) == slot:
                return item
        raise WalletPoolError(f"wallet slot does not exist: {slot}")

    def keyfile_path(self, slot: str) -> Path:
        item = self.wallet(slot)
        name = str(item.get("keyfile", ""))
        if not name or Path(name).name != name:
            raise WalletPoolError(f"wallet keyfile is invalid for {slot}")
        path = self.path.parent / name
        if not path.is_file():
            raise WalletPoolError(f"wallet keyfile is missing for {slot}")
        return path

    def select(self, now: int) -> WalletAssignment:
        return self.select_many(1, now)[0]

    def select_many(self, count: int, now: int) -> tuple[WalletAssignment, ...]:
        if count < 1:
            return ()
        with self._lock:
            registry = self._read()
            wallets = [
                item
                for item in registry.get("wallets", [])
                if isinstance(item, dict) and item.get("enabled", True)
            ]
            if not wallets:
                raise WalletPoolError("wallet pool is empty")
            if len(wallets) < count:
                raise WalletPoolError(
                    f"wallet pool needs {count} enabled wallets; found {len(wallets)}"
                )
            selected = sorted(
                wallets,
                key=lambda item: (
                    int(item.get("pending", 0)),
                    int(item.get("assignment_count", 0)),
                    int(item.get("last_assigned_at", 0)),
                    str(item.get("slot", "")),
                ),
            )[:count]
            for item in selected:
                item["assignment_count"] = int(item.get("assignment_count", 0)) + 1
                item["last_assigned_at"] = now
            self._write(registry)
            return tuple(
                WalletAssignment(
                    slot=str(item["slot"]),
                    address=str(item["address"]),
                )
                for item in selected
            )

    def state(self) -> dict[str, Any]:
        wallets = self.wallets()
        return {
            "configured": bool(wallets),
            "wallets": len(wallets),
            "enabled": sum(bool(item.get("enabled", True)) for item in wallets),
            "addresses": [str(item.get("address", "")) for item in wallets],
        }


def write_registry(path: str | Path, wallets: list[dict[str, Any]]) -> None:
    pool = WalletPool(path)
    pool._write({"version": 1, "wallets": wallets})
