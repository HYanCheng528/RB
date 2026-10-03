from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
from collections import Counter
from pathlib import Path
from typing import Any

from eth_account import Account


def _mode(path: Path) -> str:
    return oct(stat.S_IMODE(path.stat().st_mode))


def _contains_plaintext_secret(value: Any) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in {"private_key", "privatekey", "mnemonic", "seed"}:
                return True
            if _contains_plaintext_secret(item):
                return True
    elif isinstance(value, list):
        return any(_contains_plaintext_secret(item) for item in value)
    return False


def audit(args: argparse.Namespace) -> dict[str, Any]:
    password = os.getenv("LAUNCH_KEYSTORE_PASSWORD", "").strip()
    if len(password) < 12:
        raise RuntimeError("LAUNCH_KEYSTORE_PASSWORD is missing or too short")

    registry_path = Path(args.registry)
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    wallets = [item for item in registry.get("wallets", []) if isinstance(item, dict)]
    groups = [item for item in registry.get("groups", []) if isinstance(item, dict)]
    issues: list[str] = []

    if _contains_plaintext_secret(registry):
        issues.append("registry contains a plaintext secret field")
    addresses = [str(item.get("address", "")).lower() for item in wallets]
    slots = [str(item.get("slot", "")) for item in wallets]
    if not wallets or len(set(addresses)) != len(addresses):
        issues.append("wallet addresses are empty or duplicated")
    if len(set(slots)) != len(slots):
        issues.append("wallet slots are duplicated")

    assigned = [str(slot) for group in groups for slot in group.get("wallet_slots", [])]
    if Counter(assigned) != Counter(slots):
        issues.append("group membership does not match the wallet registry")
    active = [item for item in groups if str(item.get("state", "")) == "active"]
    if len(active) != 1 or str(active[0].get("group_id", "")) != str(
        registry.get("active_group_id", "")
    ):
        issues.append("registry does not contain exactly one matching active group")

    verified = 0
    mode_600 = 0
    for wallet in wallets:
        keyfile = registry_path.parent / str(wallet.get("keyfile", ""))
        if not keyfile.is_file():
            issues.append(f"missing keyfile for {wallet.get('slot', '')}")
            continue
        mode_600 += int(_mode(keyfile) == "0o600")
        try:
            encrypted = json.loads(keyfile.read_text(encoding="utf-8"))
            account = Account.from_key(Account.decrypt(encrypted, password))
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            issues.append(f"cannot decrypt {wallet.get('slot', '')}: {exc}")
            continue
        if account.address.lower() != str(wallet.get("address", "")).lower():
            issues.append(f"address mismatch for {wallet.get('slot', '')}")
            continue
        verified += 1

    transit_verified = False
    if args.transit_keyfile and args.transit_address:
        transit_path = Path(args.transit_keyfile)
        try:
            encrypted = json.loads(transit_path.read_text(encoding="utf-8"))
            transit = Account.from_key(Account.decrypt(encrypted, password))
            transit_verified = transit.address.lower() == args.transit_address.lower()
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            transit_verified = False
        if not transit_verified:
            issues.append("transit keyfile does not match the configured address")

    connection = sqlite3.connect(f"file:{Path(args.database)}?mode=ro", uri=True)
    try:
        integrity = str(connection.execute("PRAGMA quick_check").fetchone()[0])
        job_counts = {
            str(status): int(count)
            for status, count in connection.execute(
                "SELECT status, COUNT(*) FROM launch_jobs GROUP BY status"
            )
        }
    finally:
        connection.close()
    if integrity != "ok":
        issues.append(f"sqlite quick_check failed: {integrity}")

    return {
        "ok": not issues,
        "issues": issues,
        "wallets": len(wallets),
        "groups": len(groups),
        "active_group_id": str(registry.get("active_group_id", "")),
        "active_rotation_state": (
            str(active[0].get("rotation_state", "")) if len(active) == 1 else "invalid"
        ),
        "verified_keyfiles": verified,
        "mode_600_keyfiles": mode_600,
        "registry_mode": _mode(registry_path),
        "transit_verified": transit_verified,
        "database_integrity": integrity,
        "job_counts": job_counts,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--registry", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--transit-keyfile", default="")
    parser.add_argument("--transit-address", default="")
    args = parser.parse_args()
    result = audit(args)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
