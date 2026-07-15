import csv
import json

from eth_account import Account

from hotspot_radar.wallets import WalletPool, write_registry
from manage_wallets import import_csv


def test_wallet_pool_selects_distinct_slots_and_balances_assignments(tmp_path):
    registry = tmp_path / "wallets" / "registry.json"
    write_registry(
        registry,
        [
            {
                "slot": f"wallet-{index:02d}",
                "address": "0x" + f"{index:040x}",
                "keyfile": f"wallet-{index:02d}.json",
                "enabled": True,
            }
            for index in range(1, 5)
        ],
    )
    pool = WalletPool(registry)

    first = pool.select_many(3, 100)
    second = pool.select_many(1, 101)

    assert len({item.slot for item in first}) == 3
    assert second[0].slot == "wallet-04"


def test_csv_import_encrypts_keys_and_writes_only_addresses(tmp_path, monkeypatch):
    source = tmp_path / "wallets.csv"
    with source.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["slot", "private_key", "enabled"])
        writer.writeheader()
        writer.writerow(
            {
                "slot": "wallet-01",
                "private_key": "0x" + "11" * 32,  # pragma: allowlist secret
                "enabled": "true",
            }
        )
    registry = tmp_path / "vault" / "registry.json"
    monkeypatch.setenv("LAUNCH_KEYSTORE_PASSWORD", "test-password")

    rows = import_csv(source, registry, replace=False)

    stored = json.loads(registry.read_text(encoding="utf-8"))
    assert stored["wallets"][0]["address"] == rows[0]["address"]
    assert "private_key" not in registry.read_text(encoding="utf-8")
    keyfile = registry.parent / stored["wallets"][0]["keyfile"]
    decrypted = Account.decrypt(json.loads(keyfile.read_text()), "test-password")
    assert decrypted == bytes.fromhex("11" * 32)
