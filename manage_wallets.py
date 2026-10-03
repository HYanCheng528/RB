from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree

from eth_account import Account

from hotspot_radar.wallets import DEFAULT_REGISTRY_PATH, write_registry


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        description="Import launch wallets into encrypted local keyfiles"
    )
    root.add_argument(
        "command",
        choices=(
            "import",
            "import-xlsx",
            "import-transit",
            "import-transit-xlsx",
            "list",
        ),
    )
    root.add_argument("--count", type=int, default=10)
    root.add_argument("--registry", default=DEFAULT_REGISTRY_PATH)
    root.add_argument("--xlsx", default="wallet_private_key_import_template.xlsx")
    root.add_argument("--env-file", default=".secrets/hotspot.env")
    root.add_argument("--transit-keyfile", default="transit.json")
    root.add_argument("--delete-plaintext", action="store_true")
    return root


def _password() -> str:
    first = getpass.getpass("Wallet vault password: ")
    if len(first) < 12:
        raise ValueError("wallet vault password must be at least 12 characters")
    second = getpass.getpass("Repeat wallet vault password: ")
    if first != second:
        raise ValueError("wallet vault passwords do not match")
    return first


def _password_from_env_file(path: Path) -> str:
    if path.is_file():
        for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.partition("=")
            if separator and key.strip() == "LAUNCH_KEYSTORE_PASSWORD":
                password = value.strip().strip('"').strip("'")
                if len(password) < 12:
                    raise ValueError(
                        "LAUNCH_KEYSTORE_PASSWORD must contain at least 12 characters"
                    )
                return password
    password = os.getenv("LAUNCH_KEYSTORE_PASSWORD", "")
    if len(password) < 12:
        raise ValueError(
            "LAUNCH_KEYSTORE_PASSWORD is missing; configure it before XLSX import"
        )
    return password


def _xlsx_rows(path: Path) -> list[list[str]]:
    namespace = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as archive:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            shared = [
                "".join(node.text or "" for node in item.findall(".//m:t", namespace))
                for item in root.findall("m:si", namespace)
            ]
        sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))

    def column_index(reference: str) -> int:
        letters = "".join(value for value in reference if value.isalpha()).upper()
        result = 0
        for value in letters:
            result = result * 26 + ord(value) - ord("A") + 1
        return result - 1

    def cell_text(cell: ElementTree.Element) -> str:
        if cell.get("t") == "inlineStr":
            return "".join(
                node.text or "" for node in cell.findall(".//m:t", namespace)
            )
        value = cell.find("m:v", namespace)
        if value is None or value.text is None:
            return ""
        if cell.get("t") == "s":
            return shared[int(value.text)]
        return value.text

    rows: list[list[str]] = []
    for row in sheet.findall(".//m:sheetData/m:row", namespace):
        row_number = int(str(row.get("r", len(rows) + 1)) or len(rows) + 1)
        while len(rows) < row_number - 1:
            rows.append([""] * 4)
        values = [""] * 4
        for cell in row.findall("m:c", namespace):
            index = column_index(str(cell.get("r", "")))
            if 0 <= index < len(values):
                values[index] = cell_text(cell).strip()
        rows.append(values)
    return rows


def _enabled(value: str) -> bool:
    return value.strip().lower() not in {"0", "false", "no", "off", "disabled", "否"}


def _write_encrypted_wallets(
    registry_path: Path,
    records: list[tuple[str, str, str, bool]],
    password: str,
) -> int:
    if registry_path.exists():
        raise FileExistsError(
            f"{registry_path} already exists; move it aside before a fresh import"
        )
    if not 1 <= len(records) <= 50:
        raise ValueError("wallet import must contain between 1 and 50 rows")

    validated: list[tuple[str, object, str, bool]] = []
    seen_slots: set[str] = set()
    seen_addresses: set[str] = set()
    for slot, private_key, label, enabled in records:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", slot):
            raise ValueError(f"invalid wallet slot: {slot}")
        if slot.lower() in seen_slots:
            raise ValueError(f"duplicate wallet slot: {slot}")
        try:
            account = Account.from_key(private_key)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid private key in {slot}") from exc
        if account.address.lower() in seen_addresses:
            raise ValueError(f"duplicate wallet address in {slot}")
        seen_slots.add(slot.lower())
        seen_addresses.add(account.address.lower())
        validated.append((slot, account, label[:80], enabled))

    registry_path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(registry_path.parent, 0o700)
    wallets: list[dict[str, object]] = []
    for slot, account, label, enabled in validated:
        keyfile = registry_path.parent / f"{slot}.json"
        encrypted = Account.encrypt(account.key, password)
        keyfile.write_text(
            json.dumps(encrypted, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        os.chmod(keyfile, 0o600)
        wallets.append(
            {
                "slot": slot,
                "address": account.address,
                "label": label,
                "keyfile": keyfile.name,
                "enabled": enabled,
                "pending": 0,
                "assignment_count": 0,
                "last_assigned_at": 0,
                "imported_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        print(f"Imported {slot}: {account.address}")
    write_registry(registry_path, wallets)
    print(f"Encrypted wallet registry: {registry_path}")
    return 0


def import_wallets(registry_path: Path, count: int) -> int:
    if count < 1 or count > 50:
        raise ValueError("count must be between 1 and 50")
    password = _password()
    records: list[tuple[str, str, str, bool]] = []
    for index in range(1, count + 1):
        while True:
            raw = getpass.getpass(f"Private key {index}/{count} (hidden): ").strip()
            try:
                account = Account.from_key(raw)
            except (TypeError, ValueError):
                print("Invalid private key; try this slot again.")
                continue
            if any(
                Account.from_key(value[1]).address.lower() == account.address.lower()
                for value in records
            ):
                print("Duplicate wallet; try this slot again.")
                continue
            slot = f"wallet-{index:02d}"
            records.append((slot, raw, "", True))
            break
    _write_encrypted_wallets(registry_path, records, password)
    print("No plaintext private keys were written.")
    return 0


def import_xlsx(
    registry_path: Path,
    xlsx_path: Path,
    env_file: Path,
    delete_plaintext: bool,
) -> int:
    if not xlsx_path.is_file():
        raise FileNotFoundError(xlsx_path)
    rows = _xlsx_rows(xlsx_path)
    records: list[tuple[str, str, str, bool]] = []
    for index, values in enumerate(rows[1:], start=1):
        slot = values[0] or f"wallet-{index:02d}"
        private_key = values[1].strip()
        if not private_key:
            continue
        records.append((slot, private_key, values[2], _enabled(values[3])))
    password = _password_from_env_file(env_file)
    result = _write_encrypted_wallets(registry_path, records, password)

    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    if len(registry.get("wallets", [])) != len(records):
        raise RuntimeError("encrypted wallet registry verification failed")
    for item in registry["wallets"]:
        keyfile = registry_path.parent / str(item["keyfile"])
        decrypted = Account.decrypt(
            json.loads(keyfile.read_text(encoding="utf-8")),
            password,
        )
        if Account.from_key(decrypted).address.lower() != str(item["address"]).lower():
            raise RuntimeError(f"encrypted keyfile verification failed for {item['slot']}")
    if delete_plaintext:
        xlsx_path.unlink()
        print("Deleted the plaintext XLSX after encrypted-key verification.")
    return result


def list_wallets(registry_path: Path) -> int:
    if not registry_path.is_file():
        print("Wallet registry does not exist.")
        return 1
    value = json.loads(registry_path.read_text(encoding="utf-8"))
    for item in value.get("wallets", []):
        print(f"{item.get('slot')}: {item.get('address')} enabled={item.get('enabled')}")
    return 0


def import_transit_wallet(
    registry_path: Path,
    env_file: Path,
    keyfile_name: str,
) -> int:
    raw = getpass.getpass("Transit wallet private key (hidden): ").strip()
    return _write_transit_wallet(
        registry_path,
        env_file,
        keyfile_name,
        raw,
    )


def _write_transit_wallet(
    registry_path: Path,
    env_file: Path,
    keyfile_name: str,
    raw: str,
    *,
    expected_address: str = "",
) -> int:
    if Path(keyfile_name).name != keyfile_name or not keyfile_name.endswith(".json"):
        raise ValueError("transit keyfile must be a plain .json filename")
    password = _password_from_env_file(env_file)
    try:
        account = Account.from_key(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid transit wallet private key") from exc
    if expected_address and account.address.lower() != expected_address.lower():
        raise ValueError("transit wallet address does not match the private key")
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(registry_path.parent, 0o700)
    keyfile = registry_path.parent / keyfile_name
    if keyfile.exists():
        existing = Account.from_key(
            Account.decrypt(
                json.loads(keyfile.read_text(encoding="utf-8")),
                password,
            )
        )
        if existing.address.lower() != account.address.lower():
            raise FileExistsError(f"{keyfile} already contains another wallet")
        print(f"Encrypted transit wallet already verified: {account.address}")
        print(f"WALLET_TRANSIT_ADDRESS={account.address}")
        print(f"HOTSPOT_TRANSIT_KEYFILE={keyfile.resolve()}")
        return 0
    temporary = keyfile.with_suffix(".json.tmp")
    encrypted = Account.encrypt(account.key, password)
    temporary.write_text(
        json.dumps(encrypted, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    os.chmod(temporary, 0o600)
    os.replace(temporary, keyfile)
    os.chmod(keyfile, 0o600)
    verified = Account.from_key(
        Account.decrypt(json.loads(keyfile.read_text(encoding="utf-8")), password)
    )
    if verified.address.lower() != account.address.lower():
        keyfile.unlink(missing_ok=True)
        raise RuntimeError("transit keyfile verification failed")
    print(f"Encrypted transit wallet: {account.address}")
    print(f"WALLET_TRANSIT_ADDRESS={account.address}")
    print(f"HOTSPOT_TRANSIT_KEYFILE={keyfile.resolve()}")
    return 0


def import_transit_xlsx(
    registry_path: Path,
    xlsx_path: Path,
    env_file: Path,
    keyfile_name: str,
    delete_plaintext: bool,
) -> int:
    if not xlsx_path.is_file():
        raise FileNotFoundError(xlsx_path)
    rows = _xlsx_rows(xlsx_path)
    if len(rows) < 6 or len(rows[5]) < 3:
        raise ValueError("transit XLSX does not contain row 6")
    expected_address = rows[5][1].strip()
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", expected_address):
        expected_address = ""
    private_key = rows[5][2].strip()
    result = _write_transit_wallet(
        registry_path,
        env_file,
        keyfile_name,
        private_key,
        expected_address=expected_address,
    )
    if delete_plaintext:
        xlsx_path.unlink()
        print("Deleted the plaintext transit XLSX after encrypted-key verification.")
    return result


def main() -> int:
    args = parser().parse_args()
    path = Path(args.registry)
    if args.command == "import":
        return import_wallets(path, args.count)
    if args.command == "import-xlsx":
        return import_xlsx(
            path,
            Path(args.xlsx),
            Path(args.env_file),
            args.delete_plaintext,
        )
    if args.command == "import-transit":
        return import_transit_wallet(
            path,
            Path(args.env_file),
            args.transit_keyfile,
        )
    if args.command == "import-transit-xlsx":
        return import_transit_xlsx(
            path,
            Path(args.xlsx),
            Path(args.env_file),
            args.transit_keyfile,
            args.delete_plaintext,
        )
    return list_wallets(path)


if __name__ == "__main__":
    raise SystemExit(main())
