from __future__ import annotations

import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

from eth_account import Account


DEFAULT_REGISTRY_PATH = ".secrets/wallets/registry.json"
REGISTRY_VERSION = 2
DEFAULT_GROUP_SIZE = 10
DEFAULT_LAUNCH_LIMIT = 50
ASSIGNMENT_BLOCKING_ROTATION_STATES = frozenset(
    {"draining", "waiting_for_jobs", "rotating"}
)


class WalletPoolError(RuntimeError):
    pass


@dataclass(frozen=True)
class WalletAssignment:
    slot: str
    address: str


def _eth_text(value: int) -> str:
    amount = Decimal(max(0, int(value))) / Decimal(10**18)
    return format(amount.quantize(Decimal("0.00000001")), "f")


class WalletPool:
    """Persistent grouped round-robin pool backed by encrypted keyfiles."""

    _locks_guard = threading.Lock()
    _path_locks: dict[str, threading.RLock] = {}

    def __init__(
        self,
        path: str | Path = DEFAULT_REGISTRY_PATH,
        *,
        rng: object | None = None,
        group_size: int = DEFAULT_GROUP_SIZE,
        launch_limit: int = DEFAULT_LAUNCH_LIMIT,
    ) -> None:
        del rng  # Kept for compatibility with callers from the former random pool.
        self.path = Path(os.getenv("HOTSPOT_WALLET_REGISTRY", str(path)))
        self.group_size = max(1, int(group_size))
        self.launch_limit = max(1, int(launch_limit))
        lock_key = str(self.path.resolve())
        with self._locks_guard:
            self._lock = self._path_locks.setdefault(lock_key, threading.RLock())

    @property
    def configured(self) -> bool:
        return bool(self.wallets())

    def _read(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {
                "version": REGISTRY_VERSION,
                "group_size": self.group_size,
                "launch_limit_per_wallet": self.launch_limit,
                "active_group_id": "",
                "selection_cursor": 0,
                "activity_baseline_initialized": True,
                "groups": [],
                "wallets": [],
            }
        value = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not isinstance(value.get("wallets"), list):
            raise WalletPoolError("wallet registry is invalid")
        changed = self._normalize_registry(value)
        if changed:
            self._write(value)
        return value

    def _normalize_registry(self, value: dict[str, Any]) -> bool:
        changed = False
        migrated = int(value.get("version", 1) or 1) < REGISTRY_VERSION
        if value.get("version") != REGISTRY_VERSION:
            value["version"] = REGISTRY_VERSION
            changed = True
        if int(value.get("group_size", 0) or 0) < 1:
            value["group_size"] = self.group_size
            changed = True
        if int(value.get("launch_limit_per_wallet", 0) or 0) != self.launch_limit:
            value["launch_limit_per_wallet"] = self.launch_limit
            changed = True
        group_size = int(value["group_size"])
        launch_limit = int(value["launch_limit_per_wallet"])
        wallets = [item for item in value.get("wallets", []) if isinstance(item, dict)]
        if len(wallets) != len(value.get("wallets", [])):
            value["wallets"] = wallets
            changed = True

        groups = value.get("groups")
        assigned_slots = {
            str(slot)
            for group in groups or []
            if isinstance(group, dict)
            for slot in group.get("wallet_slots", [])
        }
        wallet_slots = {str(item.get("slot", "")) for item in wallets}
        if (
            not isinstance(groups, list)
            or (wallets and assigned_slots != wallet_slots)
        ):
            now = int(time.time())
            groups = []
            for offset in range(0, len(wallets), group_size):
                chunk = wallets[offset : offset + group_size]
                group_id = f"group-{len(groups) + 1:04d}"
                groups.append(
                    {
                        "group_id": group_id,
                        "state": "active" if not groups else "standby",
                        "wallet_slots": [str(item.get("slot", "")) for item in chunk],
                        "source": "imported",
                        "created_at": now,
                        "activated_at": now if not groups else 0,
                        "rotation_state": "",
                        "rotation_error": "",
                    }
                )
                for position, item in enumerate(chunk, start=1):
                    item["group_id"] = group_id
                    item["group_position"] = position
            value["groups"] = groups
            changed = True
        else:
            groups = [item for item in groups if isinstance(item, dict)]
            if len(groups) != len(value.get("groups", [])):
                value["groups"] = groups
                changed = True

        active_group_id = str(value.get("active_group_id", ""))
        group_ids = [str(item.get("group_id", "")) for item in groups]
        if active_group_id not in group_ids:
            active_group_id = group_ids[0] if group_ids else ""
            value["active_group_id"] = active_group_id
            changed = True
        active_found = False
        for group in groups:
            group_id = str(group.get("group_id", ""))
            desired = str(group.get("state", "standby"))
            if group_id == active_group_id:
                desired = "active"
                active_found = True
            elif desired == "active":
                desired = "standby"
            if group.get("state") != desired:
                group["state"] = desired
                changed = True
            for name, fallback in (
                ("rotation_state", ""),
                ("rotation_error", ""),
                ("created_at", 0),
                ("activated_at", 0),
            ):
                if name not in group:
                    group[name] = fallback
                    changed = True
        if active_group_id and not active_found:
            raise WalletPoolError("wallet registry active group is invalid")

        group_positions: dict[str, tuple[str, int]] = {}
        for group in groups:
            group_id = str(group.get("group_id", ""))
            for position, slot in enumerate(group.get("wallet_slots", []), start=1):
                group_positions[str(slot)] = (group_id, position)
        for item in wallets:
            slot = str(item.get("slot", ""))
            group_id, position = group_positions.get(slot, ("", 0))
            defaults: dict[str, Any] = {
                "enabled": True,
                "pending": 0,
                "assignment_count": 0,
                "last_assigned_at": 0,
                "funding_blocked": False,
                "funding_balance_wei": 0,
                "funding_required_wei": 0,
                "funding_checked_at": 0,
                "confirmed_launch_count": 0,
                "launch_count_baseline": 0,
                "group_id": group_id,
                "group_position": position,
            }
            for name, fallback in defaults.items():
                if name not in item:
                    item[name] = fallback
                    changed = True
            if item.get("group_id") != group_id:
                item["group_id"] = group_id
                changed = True
            if int(item.get("group_position", 0) or 0) != position:
                item["group_position"] = position
                changed = True
            confirmed = max(0, int(item.get("confirmed_launch_count", 0) or 0))
            pending = max(0, int(item.get("pending", 0) or 0))
            if confirmed > launch_limit:
                item["confirmed_launch_count"] = launch_limit
                changed = True
            if pending < 0:
                item["pending"] = 0
                changed = True

        if "selection_cursor" not in value:
            value["selection_cursor"] = 0
            changed = True
        if "activity_baseline_initialized" not in value:
            value["activity_baseline_initialized"] = not migrated
            changed = True
        elif migrated and value.get("activity_baseline_initialized") is not False:
            value["activity_baseline_initialized"] = False
            changed = True
        return changed

    def _write(self, value: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.path)
        os.chmod(self.path, 0o600)

    def wallets(self, *, active_only: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            registry = self._read()
            active_group_id = str(registry.get("active_group_id", ""))
            return [
                dict(item)
                for item in registry.get("wallets", [])
                if isinstance(item, dict)
                and (not active_only or str(item.get("group_id", "")) == active_group_id)
            ]

    def active_wallets(self) -> list[dict[str, Any]]:
        return self.wallets(active_only=True)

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

    def select_many(
        self,
        count: int,
        now: int,
        *,
        exclude_slots: Iterable[str] = (),
        exclude_addresses: Iterable[str] = (),
    ) -> tuple[WalletAssignment, ...]:
        if count < 1:
            return ()
        blocked_slots = {str(value) for value in exclude_slots}
        blocked_addresses = {str(value).lower() for value in exclude_addresses}
        with self._lock:
            registry = self._read()
            active_group_id = str(registry.get("active_group_id", ""))
            group = next(
                (
                    item
                    for item in registry.get("groups", [])
                    if isinstance(item, dict)
                    and str(item.get("group_id", "")) == active_group_id
                    and str(item.get("state", "")) == "active"
                ),
                None,
            )
            if group is None:
                raise WalletPoolError("wallet pool has no active group")
            if str(group.get("rotation_state", "")) in ASSIGNMENT_BLOCKING_ROTATION_STATES:
                raise WalletPoolError("active wallet group is draining for rotation")
            by_slot = {
                str(item.get("slot", "")): item
                for item in registry.get("wallets", [])
                if isinstance(item, dict)
            }
            ordered = [
                by_slot[str(slot)]
                for slot in group.get("wallet_slots", [])
                if str(slot) in by_slot
            ]
            limit = int(registry.get("launch_limit_per_wallet", self.launch_limit))

            def available(item: dict[str, Any], chosen: set[str]) -> bool:
                slot = str(item.get("slot", ""))
                address = str(item.get("address", "")).lower()
                return bool(
                    slot
                    and address
                    and slot not in chosen
                    and slot not in blocked_slots
                    and address not in blocked_addresses
                    and item.get("enabled", True)
                    and not item.get("funding_blocked", False)
                    and int(item.get("confirmed_launch_count", 0) or 0)
                    + int(item.get("pending", 0) or 0)
                    < limit
                )

            eligible = [item for item in ordered if available(item, set())]
            if not eligible:
                raise WalletPoolError("active wallet group has no available funded wallets")
            if len(eligible) < count:
                raise WalletPoolError(
                    f"active wallet group needs {count} available funded wallets; "
                    f"found {len(eligible)}"
                )

            cursor = int(registry.get("selection_cursor", 0) or 0) % len(ordered)
            selected: list[dict[str, Any]] = []
            chosen_slots: set[str] = set()
            for _ in range(count):
                chosen: dict[str, Any] | None = None
                for offset in range(len(ordered)):
                    index = (cursor + offset) % len(ordered)
                    candidate = ordered[index]
                    if not available(candidate, chosen_slots):
                        continue
                    chosen = candidate
                    cursor = (index + 1) % len(ordered)
                    break
                if chosen is None:
                    raise WalletPoolError("wallet round-robin selection became inconsistent")
                chosen_slots.add(str(chosen.get("slot", "")))
                selected.append(chosen)

            registry["selection_cursor"] = cursor
            for item in selected:
                item["pending"] = int(item.get("pending", 0) or 0) + 1
                item["assignment_count"] = int(item.get("assignment_count", 0) or 0) + 1
                item["last_assigned_at"] = now
            self._write(registry)
            return tuple(
                WalletAssignment(slot=str(item["slot"]), address=str(item["address"]))
                for item in selected
            )

    def release_assignments(self, slots: Iterable[str]) -> None:
        releases: dict[str, int] = {}
        for slot in slots:
            releases[str(slot)] = releases.get(str(slot), 0) + 1
        if not releases:
            return
        with self._lock:
            registry = self._read()
            changed = False
            for item in registry.get("wallets", []):
                if not isinstance(item, dict):
                    continue
                slot = str(item.get("slot", ""))
                amount = releases.get(slot, 0)
                if not amount:
                    continue
                item["pending"] = max(0, int(item.get("pending", 0) or 0) - amount)
                changed = True
            if changed:
                self._write(registry)

    def initialize_activity_baselines(self, confirmed_totals: dict[str, int]) -> bool:
        normalized = {str(key).lower(): max(0, int(value)) for key, value in confirmed_totals.items()}
        with self._lock:
            registry = self._read()
            if bool(registry.get("activity_baseline_initialized", False)):
                return False
            for item in registry.get("wallets", []):
                if not isinstance(item, dict):
                    continue
                address = str(item.get("address", "")).lower()
                item["launch_count_baseline"] = normalized.get(address, 0)
                item["confirmed_launch_count"] = 0
                item["pending"] = 0
            registry["activity_baseline_initialized"] = True
            self._write(registry)
            return True

    def sync_activity(
        self,
        confirmed_totals: dict[str, int],
        pending_counts: dict[str, int],
    ) -> None:
        confirmed = {str(key).lower(): max(0, int(value)) for key, value in confirmed_totals.items()}
        pending = {str(key).lower(): max(0, int(value)) for key, value in pending_counts.items()}
        with self._lock:
            registry = self._read()
            changed = False
            limit = int(registry.get("launch_limit_per_wallet", self.launch_limit))
            for item in registry.get("wallets", []):
                if not isinstance(item, dict):
                    continue
                address = str(item.get("address", "")).lower()
                baseline = max(0, int(item.get("launch_count_baseline", 0) or 0))
                current_confirmed = max(0, confirmed.get(address, 0) - baseline)
                current_pending = pending.get(address, 0)
                current_confirmed = min(limit, current_confirmed)
                if int(item.get("confirmed_launch_count", 0) or 0) != current_confirmed:
                    item["confirmed_launch_count"] = current_confirmed
                    changed = True
                if int(item.get("pending", 0) or 0) != current_pending:
                    item["pending"] = current_pending
                    changed = True
            if changed:
                self._write(registry)

    def mark_underfunded(
        self,
        slot: str,
        *,
        now: int,
        balance_wei: int,
        required_wei: int,
    ) -> None:
        with self._lock:
            registry = self._read()
            for item in registry.get("wallets", []):
                if not isinstance(item, dict) or str(item.get("slot")) != slot:
                    continue
                if not item.get("funding_blocked", False):
                    item["funding_blocked_at"] = now
                item["funding_blocked"] = True
                item["funding_balance_wei"] = max(0, int(balance_wei))
                item["funding_required_wei"] = max(0, int(required_wei))
                item["funding_checked_at"] = now
                self._write(registry)
                return
            raise WalletPoolError(f"wallet slot does not exist: {slot}")

    def update_funding(
        self,
        balances: dict[str, int],
        *,
        required_wei: int,
        now: int,
        preserve_blocked_requirement: bool = False,
    ) -> dict[str, int]:
        normalized = {str(slot): max(0, int(value)) for slot, value in balances.items()}
        recovered = 0
        with self._lock:
            registry = self._read()
            changed = False
            for item in registry.get("wallets", []):
                if not isinstance(item, dict) or not item.get("enabled", True):
                    continue
                slot = str(item.get("slot", ""))
                if slot not in normalized:
                    continue
                balance = normalized[slot]
                was_blocked = bool(item.get("funding_blocked", False))
                wallet_required = int(required_wei)
                if preserve_blocked_requirement and was_blocked:
                    wallet_required = max(
                        wallet_required,
                        int(item.get("funding_required_wei", 0) or 0),
                    )
                is_blocked = balance < wallet_required
                item["funding_balance_wei"] = balance
                item["funding_required_wei"] = wallet_required
                item["funding_checked_at"] = now
                item["funding_blocked"] = is_blocked
                if is_blocked and not was_blocked:
                    item["funding_blocked_at"] = now
                elif was_blocked and not is_blocked:
                    recovered += 1
                    item["funding_recovered_at"] = now
                changed = True
            if changed:
                self._write(registry)
            active_group_id = str(registry.get("active_group_id", ""))
            active = [
                item
                for item in registry.get("wallets", [])
                if isinstance(item, dict)
                and item.get("enabled", True)
                and str(item.get("group_id", "")) == active_group_id
            ]
            blocked = sum(bool(item.get("funding_blocked", False)) for item in active)
        return {"blocked": blocked, "recovered": recovered}

    def group(self, group_id: str) -> dict[str, Any]:
        state = self.state()
        for group in state.get("groups", []):
            if str(group.get("group_id", "")) == group_id:
                return group
        raise WalletPoolError(f"wallet group does not exist: {group_id}")

    def group_wallets(self, group_id: str) -> list[dict[str, Any]]:
        return list(self.group(group_id).get("wallets", []))

    def active_group_at_limit(self) -> bool:
        return self.active_group_at_threshold(self.launch_limit)

    def active_group_at_threshold(self, confirmed_threshold: int) -> bool:
        threshold = max(1, int(confirmed_threshold))
        state = self.state()
        group_id = str(state.get("active_group_id", ""))
        group = next(
            (item for item in state.get("groups", []) if item.get("group_id") == group_id),
            None,
        )
        wallets = list(group.get("wallets", [])) if group else []
        return bool(
            group
            and group.get("wallet_count") == self.group_size
            and wallets
            and all(
                int(item.get("confirmed_launches", 0) or 0) >= threshold
                for item in wallets
            )
        )

    def set_group_rotation(
        self,
        group_id: str,
        state: str,
        *,
        error: str = "",
        now: int | None = None,
    ) -> None:
        with self._lock:
            registry = self._read()
            for group in registry.get("groups", []):
                if not isinstance(group, dict) or str(group.get("group_id", "")) != group_id:
                    continue
                group["rotation_state"] = state
                group["rotation_error"] = error[:500]
                group["rotation_updated_at"] = int(now or time.time())
                self._write(registry)
                return
            raise WalletPoolError(f"wallet group does not exist: {group_id}")

    def set_group_funding_target(self, group_id: str, per_wallet_wei: int) -> None:
        with self._lock:
            registry = self._read()
            for group in registry.get("groups", []):
                if not isinstance(group, dict) or str(group.get("group_id", "")) != group_id:
                    continue
                group["funding_target_per_wallet_wei"] = max(0, int(per_wallet_wei))
                self._write(registry)
                return
            raise WalletPoolError(f"wallet group does not exist: {group_id}")

    def ensure_standby_group(
        self,
        password: str,
        *,
        now: int | None = None,
        reuse_existing: bool = True,
    ) -> str:
        if len(password) < 12:
            raise WalletPoolError("wallet vault password must be at least 12 characters")
        with self._lock:
            registry = self._read()
            if reuse_existing:
                for group in registry.get("groups", []):
                    if isinstance(group, dict) and str(group.get("state", "")) == "standby":
                        return str(group.get("group_id", ""))

            sequence = 1
            for group in registry.get("groups", []):
                try:
                    sequence = max(sequence, int(str(group.get("group_id", "0")).rsplit("-", 1)[-1]) + 1)
                except ValueError:
                    continue
            group_id = f"group-{sequence:04d}"
            existing_addresses = {
                str(item.get("address", "")).lower()
                for item in registry.get("wallets", [])
                if isinstance(item, dict)
            }
            referenced_keyfiles = {
                str(item.get("keyfile", ""))
                for item in registry.get("wallets", [])
                if isinstance(item, dict) and item.get("keyfile")
            }
            created_files: list[Path] = []
            new_wallets: list[dict[str, Any]] = []
            created_at = int(now or time.time())
            try:
                for position in range(1, int(registry.get("group_size", self.group_size)) + 1):
                    slot = f"g{sequence:04d}-w{position:02d}"
                    keyfile = self.path.parent / f"{slot}.json"
                    if keyfile.exists():
                        if keyfile.name in referenced_keyfiles:
                            raise WalletPoolError(
                                f"generated wallet keyfile is already registered: {keyfile.name}"
                            )
                        try:
                            encrypted = json.loads(keyfile.read_text(encoding="utf-8"))
                            account = Account.from_key(Account.decrypt(encrypted, password))
                        except (ValueError, KeyError, json.JSONDecodeError) as exc:
                            raise WalletPoolError(
                                f"cannot recover orphaned wallet keyfile {keyfile.name}: {exc}"
                            ) from exc
                        os.chmod(keyfile, 0o600)
                    else:
                        account = Account.create(extra_entropy=secrets.token_bytes(32))
                        while account.address.lower() in existing_addresses:
                            account = Account.create(extra_entropy=secrets.token_bytes(32))
                        temporary = keyfile.with_suffix(".json.tmp")
                        encrypted = Account.encrypt(account.key, password)
                        temporary.write_text(
                            json.dumps(encrypted, separators=(",", ":")) + "\n",
                            encoding="utf-8",
                        )
                        os.chmod(temporary, 0o600)
                        os.replace(temporary, keyfile)
                        os.chmod(keyfile, 0o600)
                        created_files.append(keyfile)
                    if account.address.lower() in existing_addresses:
                        raise WalletPoolError(
                            f"generated wallet address is already registered: {account.address}"
                        )
                    existing_addresses.add(account.address.lower())
                    new_wallets.append(
                        {
                            "slot": slot,
                            "address": account.address,
                            "label": f"{group_id} wallet {position}",
                            "keyfile": keyfile.name,
                            "enabled": True,
                            "pending": 0,
                            "assignment_count": 0,
                            "last_assigned_at": 0,
                            "funding_blocked": True,
                            "funding_balance_wei": 0,
                            "funding_required_wei": 0,
                            "funding_checked_at": 0,
                            "confirmed_launch_count": 0,
                            "launch_count_baseline": 0,
                            "group_id": group_id,
                            "group_position": position,
                            "generated_at": created_at,
                        }
                    )
                registry["wallets"].extend(new_wallets)
                registry["groups"].append(
                    {
                        "group_id": group_id,
                        "state": "standby",
                        "wallet_slots": [str(item["slot"]) for item in new_wallets],
                        "source": "generated",
                        "created_at": created_at,
                        "activated_at": 0,
                        "rotation_state": "",
                        "rotation_error": "",
                    }
                )
                self._write(registry)
            except Exception:
                for keyfile in created_files:
                    try:
                        keyfile.unlink()
                    except OSError:
                        pass
                raise
            return group_id

    def retire_group(self, group_id: str, *, now: int | None = None) -> None:
        retired_at = int(now or time.time())
        with self._lock:
            registry = self._read()
            if str(registry.get("active_group_id", "")) == group_id:
                raise WalletPoolError("cannot retire the active wallet group")
            for group in registry.get("groups", []):
                if not isinstance(group, dict) or str(group.get("group_id", "")) != group_id:
                    continue
                group["state"] = "retired"
                group["retired_at"] = retired_at
                group["rotation_state"] = ""
                group["rotation_error"] = ""
                self._write(registry)
                return
            raise WalletPoolError(f"wallet group does not exist: {group_id}")

    def activate_group(
        self,
        group_id: str,
        confirmed_totals: dict[str, int],
        *,
        now: int | None = None,
    ) -> None:
        normalized = {str(key).lower(): max(0, int(value)) for key, value in confirmed_totals.items()}
        activated_at = int(now or time.time())
        with self._lock:
            registry = self._read()
            old_group_id = str(registry.get("active_group_id", ""))
            found = False
            for group in registry.get("groups", []):
                if not isinstance(group, dict):
                    continue
                current_id = str(group.get("group_id", ""))
                if current_id == group_id:
                    group["state"] = "active"
                    group["activated_at"] = activated_at
                    group["rotation_state"] = ""
                    group["rotation_error"] = ""
                    found = True
                elif current_id == old_group_id:
                    group["state"] = "retired"
                    group["retired_at"] = activated_at
            if not found:
                raise WalletPoolError(f"wallet group does not exist: {group_id}")
            for item in registry.get("wallets", []):
                if not isinstance(item, dict) or str(item.get("group_id", "")) != group_id:
                    continue
                address = str(item.get("address", "")).lower()
                item["launch_count_baseline"] = normalized.get(address, 0)
                item["confirmed_launch_count"] = 0
                item["pending"] = 0
            registry["active_group_id"] = group_id
            registry["selection_cursor"] = 0
            self._write(registry)

    def state(self) -> dict[str, Any]:
        with self._lock:
            registry = self._read()
            wallets = [dict(item) for item in registry.get("wallets", []) if isinstance(item, dict)]
            active_group_id = str(registry.get("active_group_id", ""))
            limit = int(registry.get("launch_limit_per_wallet", self.launch_limit))
            by_slot = {str(item.get("slot", "")): item for item in wallets}
            groups: list[dict[str, Any]] = []
            for raw_group in registry.get("groups", []):
                if not isinstance(raw_group, dict):
                    continue
                group_wallets: list[dict[str, Any]] = []
                for slot in raw_group.get("wallet_slots", []):
                    item = by_slot.get(str(slot))
                    if item is None:
                        continue
                    confirmed = max(0, int(item.get("confirmed_launch_count", 0) or 0))
                    pending = max(0, int(item.get("pending", 0) or 0))
                    balance = max(0, int(item.get("funding_balance_wei", 0) or 0))
                    if not item.get("enabled", True):
                        status = "disabled"
                    elif confirmed >= limit:
                        status = "limit_reached"
                    elif item.get("funding_blocked", False):
                        status = "underfunded"
                    elif str(raw_group.get("state", "")) != "active":
                        status = str(raw_group.get("state", "standby"))
                    else:
                        status = "available"
                    group_wallets.append(
                        {
                            "slot": str(item.get("slot", "")),
                            "address": str(item.get("address", "")),
                            "position": int(item.get("group_position", 0) or 0),
                            "enabled": bool(item.get("enabled", True)),
                            "status": status,
                            "balance_wei": balance,
                            "balance_eth": _eth_text(balance),
                            "balance_checked_at": int(item.get("funding_checked_at", 0) or 0),
                            "required_wei": int(item.get("funding_required_wei", 0) or 0),
                            "confirmed_launches": confirmed,
                            "pending_launches": pending,
                            "launch_limit": limit,
                        }
                    )
                total_balance = sum(int(item["balance_wei"]) for item in group_wallets)
                confirmed_total = sum(int(item["confirmed_launches"]) for item in group_wallets)
                groups.append(
                    {
                        "group_id": str(raw_group.get("group_id", "")),
                        "state": str(raw_group.get("state", "standby")),
                        "source": str(raw_group.get("source", "")),
                        "created_at": int(raw_group.get("created_at", 0) or 0),
                        "activated_at": int(raw_group.get("activated_at", 0) or 0),
                        "rotation_state": str(raw_group.get("rotation_state", "")),
                        "rotation_error": str(raw_group.get("rotation_error", "")),
                        "funding_target_per_wallet_wei": int(
                            raw_group.get("funding_target_per_wallet_wei", 0) or 0
                        ),
                        "wallet_count": len(group_wallets),
                        "total_balance_wei": total_balance,
                        "total_balance_eth": _eth_text(total_balance),
                        "confirmed_launches": confirmed_total,
                        "launch_capacity": len(group_wallets) * limit,
                        "at_limit": bool(group_wallets) and all(
                            int(item["confirmed_launches"]) >= limit for item in group_wallets
                        ),
                        "wallets": group_wallets,
                    }
                )

            active_wallets = [
                item for item in wallets
                if str(item.get("group_id", "")) == active_group_id
                and bool(item.get("enabled", True))
            ]
            active_group = next(
                (
                    item
                    for item in groups
                    if str(item.get("group_id", "")) == active_group_id
                ),
                {},
            )
            assignments_blocked = str(
                active_group.get("rotation_state", "")
            ) in ASSIGNMENT_BLOCKING_ROTATION_STATES
            available = (
                []
                if assignments_blocked
                else [
                    item for item in active_wallets
                    if not bool(item.get("funding_blocked", False))
                    and int(item.get("confirmed_launch_count", 0) or 0)
                    + int(item.get("pending", 0) or 0) < limit
                ]
            )
            blocked = [item for item in active_wallets if bool(item.get("funding_blocked", False))]
            return {
                "configured": bool(wallets),
                "wallets": len(wallets),
                "enabled": len(active_wallets),
                "available": len(available),
                "assignments_blocked": assignments_blocked,
                "funding_blocked": len(blocked),
                "funding_blocked_slots": [str(item.get("slot", "")) for item in blocked],
                "addresses": [str(item.get("address", "")) for item in wallets],
                "active_addresses": [str(item.get("address", "")) for item in active_wallets],
                "group_size": int(registry.get("group_size", self.group_size)),
                "launch_limit_per_wallet": limit,
                "active_group_id": active_group_id,
                "selection_cursor": int(registry.get("selection_cursor", 0) or 0),
                "groups": groups,
            }


def write_registry(path: str | Path, wallets: list[dict[str, Any]]) -> None:
    pool = WalletPool(path)
    with pool._lock:
        value: dict[str, Any] = {"version": REGISTRY_VERSION, "wallets": wallets}
        pool._normalize_registry(value)
        pool._write(value)
