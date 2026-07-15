from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import re
from pathlib import Path
from typing import Any

from eth_account import Account

from hotspot_radar.wallets import WalletPool, write_registry
from run_hotspot import load_env_file


SLOT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
PRIVATE_KEY_RE = re.compile(r"(?:0x)?([0-9A-Fa-f]{64})")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        description="Manage manually imported launch wallets"
    )
    root.add_argument("--env-file", default=".secrets/hotspot.env")
    root.add_argument("--registry", default=".secrets/wallets/registry.json")
    sub = root.add_subparsers(dest="command", required=True)

    import_csv = sub.add_parser(
        "import-csv", help="encrypt wallets from a local CSV file"
    )
    import_csv.add_argument("path")
    import_csv.add_argument("--replace", action="store_true")
    sub.add_parser("list", help="show imported wallet slots and addresses")
    return root


def _password() -> str:
    value = os.getenv("LAUNCH_KEYSTORE_PASSWORD", "")
    if value:
        return value
    first = getpass.getpass("Keystore password: ")
    second = getpass.getpass("Confirm password: ")
    if first != second:
        raise ValueError("passwords do not match")
    if not first:
        raise ValueError("keystore password cannot be empty")
    return first


def _enabled(value: str) -> bool:
    normalized = value.strip().lower()
    return normalized not in {"0", "false", "no", "off", "disabled"}


def _read_rows(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(path)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or not {"slot", "private_key"}.issubset(
            reader.fieldnames
        ):
            raise ValueError("CSV headers must include slot and private_key")
        rows: list[dict[str, Any]] = []
        seen_slots: set[str] = set()
        seen_addresses: set[str] = set()
        for row_number, row in enumerate(reader, start=2):
            slot = str(row.get("slot", "")).strip()
            raw_key = str(row.get("private_key", "")).strip()
            if not slot and not raw_key:
                continue
            if not SLOT_RE.fullmatch(slot):
                raise ValueError(f"invalid wallet slot on CSV row {row_number}")
            match = PRIVATE_KEY_RE.fullmatch(raw_key)
            if not match:
                raise ValueError(f"invalid private key on CSV row {row_number}")
            account = Account.from_key(bytes.fromhex(match.group(1)))
            address_key = account.address.lower()
            if slot in seen_slots:
                raise ValueError(f"duplicate wallet slot: {slot}")
            if address_key in seen_addresses:
                raise ValueError(f"duplicate wallet address on CSV row {row_number}")
            seen_slots.add(slot)
            seen_addresses.add(address_key)
            rows.append(
                {
                    "slot": slot,
                    "address": account.address,
                    "private_key": bytes.fromhex(match.group(1)),
                    "enabled": _enabled(str(row.get("enabled", "true"))),
                }
            )
    if not rows:
        raise ValueError("CSV contains no wallets")
    return rows


def _write_private_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
    os.chmod(path, 0o600)


def import_csv(path: Path, registry_path: Path, replace: bool) -> list[dict[str, Any]]:
    if registry_path.exists() and not replace:
        raise FileExistsError(
            "wallet registry already exists; pass --replace to overwrite it"
        )
    rows = _read_rows(path)
    password = _password()
    registry_rows: list[dict[str, Any]] = []
    encrypted: list[tuple[Path, dict[str, Any]]] = []
    for row in rows:
        keyfile_name = f"{row['slot']}.json"
        keyfile_path = registry_path.parent / keyfile_name
        encrypted.append((keyfile_path, Account.encrypt(row["private_key"], password)))
        registry_rows.append(
            {
                "slot": row["slot"],
                "address": row["address"],
                "keyfile": keyfile_name,
                "enabled": row["enabled"],
                "assignment_count": 0,
                "last_assigned_at": 0,
            }
        )
    for keyfile_path, value in encrypted:
        _write_private_json(keyfile_path, value)
    write_registry(registry_path, registry_rows)
    return registry_rows


def main() -> int:
    args = parser().parse_args()
    load_env_file(args.env_file)
    registry_path = Path(args.registry)
    if args.command == "import-csv":
        rows = import_csv(Path(args.path), registry_path, args.replace)
        print(f"Imported {len(rows)} encrypted wallets into {registry_path}")
        return 0

    pool = WalletPool(registry_path)
    for wallet in pool.wallets():
        state = "enabled" if wallet.get("enabled", True) else "disabled"
        print(f"{wallet.get('slot')}\t{wallet.get('address')}\t{state}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
