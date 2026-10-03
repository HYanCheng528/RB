from __future__ import annotations

import json
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, TYPE_CHECKING

from eth_account import Account
from eth_utils import is_address, to_checksum_address

from .http_rpc import HttpRpcClient
from .wallets import WalletPool, WalletPoolError
from .wss_rpc import WssRpcClient, WssRpcError

if TYPE_CHECKING:
    from .config import HotspotSettings
    from .storage import HotspotStore


class WalletLifecycleError(RuntimeError):
    pass


TransactionRpc = HttpRpcClient | WssRpcClient
NATIVE_TRANSFER_GAS_PRICE_MIN_BPS = 11_000


def _raw_transaction(signed: Any) -> bytes:
    value = getattr(signed, "raw_transaction", getattr(signed, "rawTransaction", None))
    if value is None:
        raise WalletLifecycleError("eth-account returned no signed transaction bytes")
    return value


class WalletLifecycleManager:
    """Monitors grouped wallets and performs explicit sweep/rotation operations."""

    def __init__(
        self,
        settings: HotspotSettings,
        pool: WalletPool,
        store: HotspotStore,
        *,
        master_enabled: Callable[[], bool],
        wake_publisher: Callable[[], None],
        operation_gate: Any | None = None,
        exclusive_wallet_busy: Callable[[], bool] | None = None,
        launch_platform: Callable[[], str] | None = None,
        public_rpc: HttpRpcClient | None = None,
        transaction_rpc: TransactionRpc | None = None,
    ) -> None:
        self.settings = settings
        self.pool = pool
        self.store = store
        self._master_enabled = master_enabled
        self._wake_publisher = wake_publisher
        self._operation_gate = operation_gate or threading.RLock()
        self._exclusive_wallet_busy = exclusive_wallet_busy or (lambda: False)
        self._launch_platform = launch_platform or (lambda: "flap")
        self.public_rpc = public_rpc or HttpRpcClient(
            settings.wallet_balance_public_rpc_url,
            timeout=settings.request_timeout_seconds,
        )
        transaction_wss_url = getattr(settings, "robinhood_wss_url", "")
        transaction_http_url = getattr(settings, "robinhood_http_url", "")
        self.transaction_rpc = transaction_rpc or (
            HttpRpcClient(
                transaction_http_url,
                timeout=settings.request_timeout_seconds,
            )
            if transaction_http_url
            else (
                WssRpcClient(
                    transaction_wss_url,
                    timeout=settings.request_timeout_seconds,
                )
                if transaction_wss_url
                else None
            )
        )
        self._lock = threading.RLock()
        self._public_rpc_lock = threading.Lock()
        self._transaction_rpc_lock = threading.Lock()
        self._stop = threading.Event()
        self._refresh = threading.Event()
        self._thread: threading.Thread | None = None
        self._operation_thread: threading.Thread | None = None
        self._last_refresh_at = 0
        self._last_refresh_error = ""
        self._required_wei = 0
        self._gas_price_wei = 0
        self._queued_refresh_groups: deque[str] = deque()
        self._queued_refresh_group_ids: set[str] = set()
        self._refreshing_group_id = ""
        self._group_refresh_at: dict[str, int] = {}
        self._group_refresh_errors: dict[str, str] = {}
        self._operation: dict[str, Any] = {
            "status": "idle",
            "kind": "",
            "group_id": "",
            "started_at": 0,
            "finished_at": 0,
            "transactions": 0,
            "error": "",
        }

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._refresh.set()
            self._thread = threading.Thread(
                target=self._run,
                name="wallet-balance-monitor",
                daemon=True,
            )
            self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._refresh.set()
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=self.settings.request_timeout_seconds + 5)
        operation = self._operation_thread
        if operation and operation is not threading.current_thread():
            operation.join(timeout=self.settings.receipt_timeout_seconds + 10)
        self.public_rpc.close()
        if self.transaction_rpc is not None:
            self.transaction_rpc.close()

    def trigger_refresh(self, group_id: str | None = None) -> bool:
        if group_id:
            self.pool.group(group_id)
            with self._lock:
                if group_id not in self._queued_refresh_group_ids:
                    self._queued_refresh_groups.append(group_id)
                    self._queued_refresh_group_ids.add(group_id)
        self._refresh.set()
        return True

    def _next_refresh_group(self) -> str:
        with self._lock:
            if self._queued_refresh_groups:
                group_id = self._queued_refresh_groups.popleft()
                self._queued_refresh_group_ids.discard(group_id)
                return group_id
        return str(self.pool.state().get("active_group_id", ""))

    def _record_refresh_error(self, group_id: str, error: Exception) -> None:
        detail = str(error)[:500]
        active_group_id = str(self.pool.state().get("active_group_id", ""))
        with self._lock:
            if group_id:
                self._group_refresh_errors[group_id] = detail
            if group_id == active_group_id:
                self._last_refresh_error = detail

    def _run(self) -> None:
        interval = max(10, int(self.settings.wallet_balance_refresh_seconds))
        while not self._stop.is_set():
            self._refresh.clear()
            group_id = self._next_refresh_group()
            with self._lock:
                self._refreshing_group_id = group_id
            try:
                if group_id:
                    self.refresh_balances(group_id)
                    active_group_id = str(
                        self.pool.state().get("active_group_id", "")
                    )
                    if group_id == active_group_id:
                        self._maybe_start_rotation()
            except (WalletLifecycleError, WalletPoolError, WssRpcError, ValueError) as exc:
                self._record_refresh_error(group_id, exc)
            finally:
                with self._lock:
                    self._refreshing_group_id = ""
            self._refresh.wait(interval)

    def _funding_requirement(self, gas_price: int) -> int:
        funding_multiplier = max(
            int(self.settings.gas_price_multiplier_bps),
            int(getattr(self.settings, "funding_gas_price_multiplier_bps", 20_000)),
        )
        adjusted_gas_price = (
            max(1, int(gas_price)) * funding_multiplier + 9_999
        ) // 10_000
        platform = str(self._launch_platform() or "flap").strip().lower()
        if platform == "noxa":
            estimated_gas = max(
                21_000,
                int(
                    getattr(
                        self.settings,
                        "noxa_funding_estimated_gas_units",
                        16_000_000,
                    )
                ),
            )
            transaction_value = int(
                getattr(self.settings, "noxa_launch_fee_wei", 0)
            ) + int(getattr(self.settings, "noxa_initial_buy_wei", 0))
        else:
            estimated_gas = max(
                21_000,
                int(self.settings.funding_estimated_gas_units),
            )
            transaction_value = int(self.settings.initial_quote_wei)
        gas_limit = (
            estimated_gas * self.settings.gas_limit_multiplier_bps + 9_999
        ) // 10_000
        return transaction_value + gas_limit * adjusted_gas_price

    def _refresh_balances_from_rpc(
        self,
        rpc: TransactionRpc,
        *,
        group_id: str,
        balance_batch_size: int,
    ) -> dict[str, Any]:
        wallets = [
            item
            for item in self.pool.group_wallets(group_id)
            if item.get("enabled", True) and item.get("slot") and item.get("address")
        ]
        if not wallets:
            raise WalletLifecycleError(f"wallet group has no enabled wallets: {group_id}")
        now = int(time.time())
        chain_raw, gas_price_raw = rpc.batch_call(
            [("eth_chainId", []), ("eth_gasPrice", [])]
        )
        chain_id = int(str(chain_raw), 16)
        if chain_id != self.settings.robinhood_chain_id:
            raise WalletLifecycleError(
                f"wallet balance RPC chain id mismatch: {chain_id}"
            )
        gas_price = max(1, int(str(gas_price_raw), 16))
        balances: dict[str, int] = {}
        batch_size = max(1, int(balance_batch_size))
        for offset in range(0, len(wallets), batch_size):
            chunk = wallets[offset : offset + batch_size]
            values = rpc.batch_call(
                [
                    ("eth_getBalance", [str(item["address"]), "latest"])
                    for item in chunk
                ]
            )
            balances.update(
                {
                    str(item["slot"]): int(str(raw), 16)
                    for item, raw in zip(chunk, values)
                }
            )
        required = self._funding_requirement(gas_price)
        result = self.pool.update_funding(
            balances,
            required_wei=required,
            now=now,
        )
        active_group_id = str(self.pool.state().get("active_group_id", ""))
        with self._lock:
            self._group_refresh_at[group_id] = now
            self._group_refresh_errors[group_id] = ""
            if group_id == active_group_id:
                self._last_refresh_at = now
                self._last_refresh_error = ""
            self._required_wei = required
            self._gas_price_wei = gas_price
        return {
            **result,
            "group_id": group_id,
            "wallets": len(wallets),
            "required_wei": required,
        }

    def refresh_balances(self, group_id: str | None = None) -> dict[str, Any]:
        target_group_id = group_id or str(
            self.pool.state().get("active_group_id", "")
        )
        if not target_group_id:
            raise WalletLifecycleError("wallet pool has no active group")
        with self._public_rpc_lock:
            return self._refresh_balances_from_rpc(
                self.public_rpc,
                group_id=target_group_id,
                balance_batch_size=50,
            )

    def _refresh_balances_after_sweep(self, group_id: str) -> dict[str, Any]:
        rpc = self.transaction_rpc
        if rpc is None:
            raise WalletLifecycleError("transaction RPC is not configured")
        with self._transaction_rpc_lock:
            return self._refresh_balances_from_rpc(
                rpc,
                group_id=group_id,
                balance_batch_size=3,
            )

    def _refresh_balances_with_retry(self, *, timeout_seconds: int = 15) -> None:
        deadline = time.monotonic() + max(1, int(timeout_seconds))
        while True:
            try:
                self.refresh_balances()
                return
            except (WalletLifecycleError, WalletPoolError, WssRpcError, ValueError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(2)

    def _operation_running(self) -> bool:
        with self._lock:
            return str(self._operation.get("status", "")) == "running"

    def _group_addresses(self, group_id: str) -> list[str]:
        return [
            str(item.get("address", ""))
            for item in self.pool.group_wallets(group_id)
            if item.get("address")
        ]

    def _sweep_disabled_reason(self, group_id: str) -> str:
        if not self.settings.wallet_transit_address:
            return "中转钱包尚未配置"
        if not is_address(self.settings.wallet_transit_address):
            return "中转钱包地址无效"
        if self._operation_running():
            return "已有资金任务正在执行"
        if self._exclusive_wallet_busy():
            return "极速狙击正在占用钱包 1；请先 STOP"
        self.pool.group(group_id)
        return ""

    def request_sweep(self, group_id: str) -> dict[str, Any]:
        with self._operation_gate:
            with self._lock:
                reason = self._sweep_disabled_reason(group_id)
                if reason:
                    raise WalletLifecycleError(reason)
                self._operation = {
                    "status": "running",
                    "kind": "manual_sweep",
                    "group_id": group_id,
                    "started_at": int(time.time()),
                    "finished_at": 0,
                    "transactions": 0,
                    "error": "",
                }
                self._operation_thread = threading.Thread(
                    target=self._run_manual_sweep,
                    args=(group_id,),
                    name=f"wallet-sweep-{group_id}",
                    daemon=True,
                )
                self._operation_thread.start()
        return {"accepted": True, "group_id": group_id}

    def _run_manual_sweep(self, group_id: str) -> None:
        try:
            self._wait_for_group_idle(group_id)
            transactions = self._sweep_group(group_id)
            refresh_error = ""
            try:
                self._refresh_balances_after_sweep(group_id)
            except Exception as exc:
                refresh_error = f"sweep completed; balance confirmation failed: {exc}"
                with self._lock:
                    self._last_refresh_error = refresh_error[:500]
            self._finish_operation(
                transactions=transactions,
                refresh_error=refresh_error,
                trigger_refresh=False,
            )
        except Exception as exc:
            self._finish_operation(error=str(exc))

    def _wait_for_group_idle(self, group_id: str) -> None:
        addresses = self._group_addresses(group_id)
        deadline = time.monotonic() + max(
            30,
            int(self.settings.receipt_timeout_seconds)
            + int(self.settings.request_timeout_seconds) * 2,
        )
        while self.store.has_inflight_launch_jobs(addresses):
            if self._stop.is_set():
                raise WalletLifecycleError("wallet service stopped while waiting to sweep")
            if time.monotonic() >= deadline:
                raise WalletLifecycleError(
                    "group still has a transaction being prepared or broadcast"
                )
            time.sleep(0.25)

    def _finish_operation(
        self,
        *,
        transactions: int = 0,
        error: str = "",
        refresh_error: str = "",
        trigger_refresh: bool = True,
    ) -> None:
        with self._lock:
            self._operation["status"] = "failed" if error else "completed"
            self._operation["finished_at"] = int(time.time())
            self._operation["transactions"] = int(transactions)
            self._operation["error"] = error[:500]
            self._operation["refresh_error"] = refresh_error[:500]
        if trigger_refresh:
            self._refresh.set()

    def _wallet_account(self, slot: str, expected_address: str) -> Any:
        try:
            keyfile = self.pool.keyfile_path(slot)
            encrypted = json.loads(keyfile.read_text(encoding="utf-8"))
            private_key = Account.decrypt(
                encrypted,
                self.settings.wallet_keystore_password,
            )
            account = Account.from_key(private_key)
        except (WalletPoolError, ValueError, KeyError, json.JSONDecodeError) as exc:
            raise WalletLifecycleError(f"cannot unlock {slot}: {exc}") from exc
        if account.address.lower() != expected_address.lower():
            raise WalletLifecycleError(f"wallet registry address mismatch for {slot}")
        return account

    def _transit_account(self) -> Any:
        raw_path = self.settings.wallet_transit_keyfile
        if not raw_path:
            raise WalletLifecycleError("中转钱包密钥尚未配置")
        path = Path(raw_path)
        if not path.is_absolute():
            path = self.pool.path.parent / path
        try:
            encrypted = json.loads(path.read_text(encoding="utf-8"))
            private_key = Account.decrypt(
                encrypted,
                self.settings.wallet_keystore_password,
            )
            account = Account.from_key(private_key)
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            raise WalletLifecycleError(f"cannot unlock transit wallet: {exc}") from exc
        if account.address.lower() != self.settings.wallet_transit_address.lower():
            raise WalletLifecycleError("transit keyfile address does not match configuration")
        return account

    def _transaction_preflight(self) -> TransactionRpc:
        rpc = self.transaction_rpc
        if rpc is None:
            raise WalletLifecycleError("transaction RPC is not configured")
        chain_id = rpc.chain_id()
        if chain_id != self.settings.robinhood_chain_id:
            raise WalletLifecycleError(f"transaction RPC chain id mismatch: {chain_id}")
        transit = to_checksum_address(self.settings.wallet_transit_address)
        if rpc.code(transit) not in {"", "0x", "0x0"}:
            raise WalletLifecycleError("transit destination must be a wallet, not a contract")
        return rpc

    def _send_native(
        self,
        rpc: TransactionRpc,
        account: Any,
        destination: str,
        *,
        value: int,
        nonce: int,
        gas_price: int,
        gas_limit: int,
    ) -> str:
        transaction = {
            "chainId": self.settings.robinhood_chain_id,
            "nonce": int(nonce),
            "gasPrice": int(gas_price),
            "gas": int(gas_limit),
            "to": to_checksum_address(destination),
            "value": int(value),
            "data": "0x",
        }
        signed = account.sign_transaction(transaction)
        tx_hash = rpc.send_raw_transaction(_raw_transaction(signed))
        receipt = rpc.wait_for_receipt(
            tx_hash,
            timeout=self.settings.receipt_timeout_seconds,
        )
        if receipt is None:
            raise WalletLifecycleError(f"transfer receipt timed out: {tx_hash}")
        if int(str(receipt.get("status", "0x0")), 16) != 1:
            raise WalletLifecycleError(f"transfer reverted: {tx_hash}")
        return tx_hash

    def _native_transfer_gas_limit(
        self,
        rpc: TransactionRpc,
        sender: str,
        destination: str,
        *,
        value: int = 0,
    ) -> int:
        estimated = rpc.estimate_gas(
            {
                "from": to_checksum_address(sender),
                "to": to_checksum_address(destination),
                "value": hex(max(0, int(value))),
                "data": "0x",
            }
        )
        return max(
            21_000,
            (
                max(21_000, int(estimated))
                * self.settings.gas_limit_multiplier_bps
                + 9_999
            )
            // 10_000,
        )

    def _native_transfer_gas_price(self, rpc: TransactionRpc) -> int:
        multiplier = max(
            NATIVE_TRANSFER_GAS_PRICE_MIN_BPS,
            int(self.settings.gas_price_multiplier_bps),
        )
        return (max(1, rpc.gas_price()) * multiplier + 9_999) // 10_000

    def _sweep_group(self, group_id: str) -> int:
        destination = self.settings.wallet_transit_address
        if not destination or not is_address(destination):
            raise WalletLifecycleError("中转钱包尚未正确配置")
        if self.store.has_inflight_launch_jobs(self._group_addresses(group_id)):
            raise WalletLifecycleError(
                "group still has a transaction being prepared or broadcast"
            )
        group_wallets = self.pool.group_wallets(group_id)
        accounts = {
            str(wallet.get("slot", "")): self._wallet_account(
                str(wallet.get("slot", "")),
                str(wallet.get("address", "")),
            )
            for wallet in group_wallets
            if wallet.get("slot")
            and wallet.get("address")
            and str(wallet.get("address", "")).lower() != destination.lower()
        }
        transactions = 0
        with self._transaction_rpc_lock:
            rpc = self._transaction_preflight()
            gas_price = self._native_transfer_gas_price(rpc)
            for wallet in group_wallets:
                slot = str(wallet.get("slot", ""))
                address = str(wallet.get("address", ""))
                if not slot or not address or address.lower() == destination.lower():
                    continue
                balance, nonce = rpc.batch_call(
                    [
                        ("eth_getBalance", [address, "pending"]),
                        ("eth_getTransactionCount", [address, "pending"]),
                    ]
                )
                gas_limit = self._native_transfer_gas_limit(
                    rpc,
                    address,
                    destination,
                )
                fee = gas_limit * gas_price
                amount = int(str(balance), 16) - fee
                if amount <= 0:
                    continue
                account = accounts[slot]
                self._send_native(
                    rpc,
                    account,
                    destination,
                    value=amount,
                    nonce=int(str(nonce), 16),
                    gas_price=gas_price,
                    gas_limit=gas_limit,
                )
                transactions += 1
        return transactions

    def _standby_group_id(self) -> str:
        for group in self.pool.state().get("groups", []):
            if str(group.get("state", "")) == "standby":
                return str(group.get("group_id", ""))
        return ""

    def _active_group_force_due(
        self,
        pool_state: dict[str, Any],
        *,
        now: int,
    ) -> bool:
        max_age = max(0, int(self.settings.wallet_force_rotate_seconds))
        if not max_age:
            return False
        active_group_id = str(pool_state.get("active_group_id", ""))
        active_group = next(
            (
                item
                for item in pool_state.get("groups", [])
                if str(item.get("group_id", "")) == active_group_id
            ),
            None,
        )
        activated_at = int(active_group.get("activated_at", 0) or 0) if active_group else 0
        return bool(activated_at and now >= activated_at + max_age)

    def _validate_standby_group(self, group_id: str) -> None:
        self._transit_account()
        wallets = self.pool.group_wallets(group_id)
        if len(wallets) != self.settings.wallet_group_size:
            raise WalletLifecycleError("standby wallet group is incomplete")
        for wallet in wallets:
            self._wallet_account(
                str(wallet.get("slot", "")),
                str(wallet.get("address", "")),
            )

    def _maybe_start_rotation(self) -> None:
        if self._operation_running() or not self._master_enabled():
            return
        now = int(time.time())
        standby_threshold = min(
            max(1, int(self.settings.wallet_standby_create_at)),
            max(1, int(self.settings.wallet_launch_limit)),
        )
        pool_state = self.pool.state()
        active_group_id = str(pool_state.get("active_group_id", ""))
        force_due = self._active_group_force_due(pool_state, now=now)
        standby_due = self.pool.active_group_at_threshold(standby_threshold)
        limit_due = self.pool.active_group_at_limit()
        if not standby_due and not force_due:
            return
        try:
            standby_group_id = self._standby_group_id()
            if not standby_group_id:
                standby_group_id = self.pool.ensure_standby_group(
                    self.settings.wallet_keystore_password,
                    now=now,
                )
            if not limit_due and not force_due:
                self.pool.set_group_rotation(active_group_id, "standby_ready")
                return
            if not self.settings.wallet_rotation_configured:
                self.pool.set_group_rotation(
                    active_group_id,
                    "waiting_for_transit",
                    error="中转钱包地址和加密密钥配置后才会自动换组",
                )
                return
            active_group = next(
                (
                    item
                    for item in pool_state.get("groups", [])
                    if str(item.get("group_id", "")) == active_group_id
                ),
                {},
            )
            if str(active_group.get("rotation_state", "")) not in {
                "draining",
                "waiting_for_jobs",
                "rotating",
            }:
                self._validate_standby_group(standby_group_id)
                self.pool.set_group_rotation(active_group_id, "draining")
            if self.store.has_nonterminal_launch_jobs(
                self._group_addresses(active_group_id)
            ):
                self.pool.set_group_rotation(active_group_id, "waiting_for_jobs")
                return
            with self._operation_gate:
                if self._exclusive_wallet_busy() or not self._master_enabled():
                    return
                with self._lock:
                    if self._operation_running():
                        return
                    self._operation = {
                        "status": "running",
                        "kind": "automatic_rotation",
                        "group_id": active_group_id,
                        "next_group_id": standby_group_id,
                        "started_at": now,
                        "finished_at": 0,
                        "transactions": 0,
                        "error": "",
                    }
                    self.pool.set_group_rotation(active_group_id, "rotating")
                    self._operation_thread = threading.Thread(
                        target=self._run_rotation,
                        args=(active_group_id, standby_group_id),
                        name=f"wallet-rotation-{active_group_id}",
                        daemon=True,
                    )
                    self._operation_thread.start()
        except Exception as exc:
            self.pool.set_group_rotation(active_group_id, "failed", error=str(exc))

    def _run_rotation(self, active_group_id: str, standby_group_id: str) -> None:
        transactions = 0
        try:
            self._validate_standby_group(standby_group_id)
            transactions += self._sweep_group(active_group_id)
            transactions += self._fund_group(standby_group_id)
            self.pool.activate_group(
                standby_group_id,
                self.store.wallet_launch_counts(),
                now=int(time.time()),
            )
            try:
                self._wait_for_group_funded(standby_group_id)
            except WalletLifecycleError as exc:
                with self._lock:
                    self._last_refresh_error = str(exc)
            self._finish_operation(transactions=transactions)
            self._wake_publisher()
        except Exception as exc:
            self.pool.set_group_rotation(active_group_id, "failed", error=str(exc))
            self._finish_operation(transactions=transactions, error=str(exc))

    def _fund_group(self, group_id: str) -> int:
        wallets = self.pool.group_wallets(group_id)
        if len(wallets) != self.settings.wallet_group_size:
            raise WalletLifecycleError("standby wallet group is incomplete")
        transactions = 0
        with self._transaction_rpc_lock:
            rpc = self._transaction_preflight()
            account = self._transit_account()
            gas_price = self._native_transfer_gas_price(rpc)
            transit_balance = rpc.balance(account.address, "pending")
            current_balances = {
                str(wallet.get("address", "")): rpc.balance(
                    str(wallet.get("address", "")), "pending"
                )
                for wallet in wallets
            }
            gas_limits = {
                address: self._native_transfer_gas_limit(
                    rpc,
                    account.address,
                    address,
                )
                for address in current_balances
            }
            per_wallet = int(
                self.pool.group(group_id).get("funding_target_per_wallet_wei", 0)
                or 0
            )
            new_target = not per_wallet
            if not per_wallet:
                estimated_fees = gas_price * sum(gas_limits.values())
                distributable = max(0, transit_balance - estimated_fees)
                total_target = min(
                    int(self.settings.wallet_group_target_total_wei),
                    distributable + sum(current_balances.values()),
                )
                per_wallet = total_target // len(wallets)
            required = self._funding_requirement(gas_price)
            if per_wallet < required:
                raise WalletLifecycleError(
                    "transit wallet balance cannot fund every wallet for one launch"
                )
            if new_target:
                self.pool.set_group_funding_target(group_id, per_wallet)
            deficits = {
                address: max(0, per_wallet - balance)
                for address, balance in current_balances.items()
            }
            transfers = {address: amount for address, amount in deficits.items() if amount}
            transfer_fees = gas_price * sum(
                gas_limits[address] for address in transfers
            )
            if transit_balance < sum(transfers.values()) + transfer_fees:
                raise WalletLifecycleError(
                    "transit wallet balance is below the persisted group funding target"
                )
            nonce = rpc.transaction_count(account.address, "pending")
            for wallet in wallets:
                address = str(wallet.get("address", ""))
                amount = transfers.get(address, 0)
                if not amount:
                    continue
                self._send_native(
                    rpc,
                    account,
                    address,
                    value=amount,
                    nonce=nonce,
                    gas_price=gas_price,
                    gas_limit=gas_limits[address],
                )
                nonce += 1
                transactions += 1
        return transactions

    def _wait_for_group_funded(
        self,
        group_id: str,
        *,
        timeout_seconds: int = 30,
    ) -> None:
        deadline = time.monotonic() + max(1, int(timeout_seconds))
        last_error = ""
        still_underfunded: list[str] = []
        while True:
            try:
                self.refresh_balances(group_id)
                refreshed_group = self.pool.group(group_id)
                still_underfunded = [
                    str(item.get("slot", ""))
                    for item in refreshed_group.get("wallets", [])
                    if int(item.get("balance_wei", 0) or 0)
                    < max(1, int(self._required_wei))
                ]
                if not still_underfunded:
                    return
                last_error = ""
            except (WalletLifecycleError, WalletPoolError, WssRpcError, ValueError) as exc:
                last_error = str(exc)
            if time.monotonic() >= deadline:
                detail = (
                    f"; last balance error: {last_error}"
                    if last_error
                    else f"; underfunded: {', '.join(still_underfunded)}"
                )
                raise WalletLifecycleError(
                    "active group refill was confirmed but the public balance snapshot "
                    f"did not catch up within {timeout_seconds} seconds{detail}"
                )
            time.sleep(2)

    def _resume_interrupted_rotation_for_start(
        self,
        active_group: dict[str, Any],
    ) -> dict[str, Any] | None:
        if str(active_group.get("rotation_state", "")) != "rotating":
            return None
        active_group_id = str(active_group.get("group_id", ""))
        standby_group_id = self._standby_group_id()
        if not standby_group_id:
            raise WalletLifecycleError(
                "interrupted rotation has no registered standby wallet group"
            )
        if self.store.has_nonterminal_launch_jobs(
            self._group_addresses(active_group_id)
        ):
            self.pool.set_group_rotation(active_group_id, "waiting_for_jobs")
            return None
        with self._lock:
            self._operation = {
                "status": "running",
                "kind": "automatic_rotation_recovery",
                "group_id": active_group_id,
                "next_group_id": standby_group_id,
                "started_at": int(time.time()),
                "finished_at": 0,
                "transactions": 0,
                "error": "",
            }
        self._run_rotation(active_group_id, standby_group_id)
        with self._lock:
            operation = dict(self._operation)
        if operation.get("status") != "completed":
            raise WalletLifecycleError(
                str(operation.get("error") or "interrupted rotation recovery failed")
            )
        return {
            "group_id": str(self.pool.state().get("active_group_id", "")),
            "funded": bool(operation.get("transactions")),
            "transactions": int(operation.get("transactions", 0) or 0),
            "recovered_rotation": True,
        }

    def _rotate_active_group_for_start(
        self,
        active_group: dict[str, Any],
        *,
        reason: str,
    ) -> dict[str, Any]:
        active_group_id = str(active_group.get("group_id", ""))
        if not self.settings.wallet_rotation_configured:
            raise WalletLifecycleError(
                "active wallet group must rotate, but the encrypted transit wallet "
                "is not configured"
            )
        if self.store.has_nonterminal_launch_jobs(
            self._group_addresses(active_group_id)
        ):
            self.pool.set_group_rotation(active_group_id, "waiting_for_jobs")
            return {
                "group_id": active_group_id,
                "funded": False,
                "transactions": 0,
                "rotation_pending": True,
                "rotation_reason": reason,
            }
        standby_group_id = self._standby_group_id()
        if not standby_group_id:
            standby_group_id = self.pool.ensure_standby_group(
                self.settings.wallet_keystore_password,
                now=int(time.time()),
            )
        self._validate_standby_group(standby_group_id)
        self.pool.set_group_rotation(active_group_id, "rotating")
        with self._lock:
            self._operation = {
                "status": "running",
                "kind": "start_rotation",
                "group_id": active_group_id,
                "next_group_id": standby_group_id,
                "rotation_reason": reason,
                "started_at": int(time.time()),
                "finished_at": 0,
                "transactions": 0,
                "error": "",
            }
        self._run_rotation(active_group_id, standby_group_id)
        with self._lock:
            operation = dict(self._operation)
        if operation.get("status") != "completed":
            raise WalletLifecycleError(
                str(operation.get("error") or "wallet group rotation at startup failed")
            )
        return {
            "group_id": str(self.pool.state().get("active_group_id", "")),
            "funded": bool(operation.get("transactions")),
            "transactions": int(operation.get("transactions", 0) or 0),
            "rotated": True,
            "rotation_reason": reason,
        }

    def prepare_active_group_for_start(self) -> dict[str, Any]:
        if self._operation_running():
            raise WalletLifecycleError("a wallet funding operation is already running")
        self._refresh_balances_with_retry()
        pool_state = self.pool.state()
        group_id = str(pool_state.get("active_group_id", ""))
        group = next(
            (
                item
                for item in pool_state.get("groups", [])
                if str(item.get("group_id", "")) == group_id
            ),
            None,
        )
        if (
            not group
            or int(group.get("wallet_count", 0) or 0)
            != self.settings.wallet_group_size
        ):
            raise WalletLifecycleError("active wallet group is incomplete")
        recovered = self._resume_interrupted_rotation_for_start(group)
        if recovered is not None:
            return recovered
        rotation_reason = ""
        if bool(group.get("at_limit")):
            rotation_reason = "launch_limit"
        elif self._active_group_force_due(pool_state, now=int(time.time())):
            rotation_reason = "force_timeout"
        if rotation_reason:
            return self._rotate_active_group_for_start(
                group,
                reason=rotation_reason,
            )
        required = max(1, int(self._required_wei))
        underfunded = [
            item
            for item in group.get("wallets", [])
            if int(item.get("balance_wei", 0) or 0) < required
        ]
        if not underfunded:
            return {"group_id": group_id, "funded": False, "transactions": 0}
        if not self.settings.wallet_rotation_configured:
            raise WalletLifecycleError(
                "active group needs gas, but the encrypted transit wallet is not configured"
            )
        with self._lock:
            if self._operation_running():
                raise WalletLifecycleError("a wallet funding operation is already running")
            self._operation = {
                "status": "running",
                "kind": "start_refill",
                "group_id": group_id,
                "started_at": int(time.time()),
                "finished_at": 0,
                "transactions": 0,
                "error": "",
            }
        transactions = 0
        try:
            self._transit_account()
            for wallet in group.get("wallets", []):
                self._wallet_account(
                    str(wallet.get("slot", "")),
                    str(wallet.get("address", "")),
                )
            transactions = self._fund_group(group_id)
            self._wait_for_group_funded(group_id)
            self._finish_operation(transactions=transactions)
            return {
                "group_id": group_id,
                "funded": bool(transactions),
                "transactions": transactions,
            }
        except Exception as exc:
            self._finish_operation(transactions=transactions, error=str(exc))
            if isinstance(exc, WalletLifecycleError):
                raise
            raise WalletLifecycleError(str(exc)) from exc

    def state(self) -> dict[str, Any]:
        pool_state = self.pool.state()
        groups: list[dict[str, Any]] = []
        operation_running = self._operation_running()
        with self._lock:
            operation = dict(self._operation)
            group_refresh_at = dict(self._group_refresh_at)
            group_refresh_errors = dict(self._group_refresh_errors)
            queued_refresh_groups = set(self._queued_refresh_group_ids)
            refreshing_group_id = self._refreshing_group_id
            last_refresh_at = self._last_refresh_at
            last_refresh_error = self._last_refresh_error
            required_wei = self._required_wei
            gas_price_wei = self._gas_price_wei
        now = int(time.time())
        force_rotate_seconds = max(
            0,
            int(self.settings.wallet_force_rotate_seconds),
        )
        for group in pool_state.get("groups", []):
            item = dict(group)
            activated_at = int(item.get("activated_at", 0) or 0)
            is_active = str(item.get("state", "")) == "active"
            force_rotate_at = (
                activated_at + force_rotate_seconds
                if is_active and activated_at and force_rotate_seconds
                else 0
            )
            item["active_age_seconds"] = (
                max(0, now - activated_at) if is_active and activated_at else 0
            )
            item["force_rotate_at"] = force_rotate_at
            item["force_rotate_remaining_seconds"] = (
                max(0, force_rotate_at - now) if force_rotate_at else 0
            )
            item["force_rotation_due"] = bool(
                force_rotate_at and now >= force_rotate_at
            )
            try:
                disabled_reason = self._sweep_disabled_reason(str(item.get("group_id", "")))
            except (WalletLifecycleError, WalletPoolError):
                disabled_reason = "钱包组状态不可用"
            item["sweep_enabled"] = not disabled_reason
            item["sweep_disabled_reason"] = disabled_reason
            group_id = str(item.get("group_id", ""))
            checked_values = [
                int(wallet.get("balance_checked_at", 0) or 0)
                for wallet in item.get("wallets", [])
                if int(wallet.get("balance_checked_at", 0) or 0) > 0
            ]
            item["balance_checked_at"] = group_refresh_at.get(
                group_id,
                min(checked_values) if checked_values else 0,
            )
            item["balance_refresh_error"] = group_refresh_errors.get(group_id, "")
            item["balance_refresh_pending"] = bool(
                group_id == refreshing_group_id or group_id in queued_refresh_groups
            )
            groups.append(item)
        return {
            "active_group_id": pool_state.get("active_group_id", ""),
            "group_size": pool_state.get("group_size", self.settings.wallet_group_size),
            "launch_limit_per_wallet": pool_state.get(
                "launch_limit_per_wallet", self.settings.wallet_launch_limit
            ),
            "standby_create_at_per_wallet": int(
                self.settings.wallet_standby_create_at
            ),
            "force_rotate_seconds": force_rotate_seconds,
            "selection_cursor": pool_state.get("selection_cursor", 0),
            "groups": groups,
            "balance_rpc_url": self.settings.wallet_balance_public_rpc_url,
            "balance_refresh_seconds": int(
                self.settings.wallet_balance_refresh_seconds
            ),
            "last_balance_refresh_at": last_refresh_at,
            "last_balance_error": last_refresh_error,
            "required_launch_balance_wei": required_wei,
            "gas_price_wei": gas_price_wei,
            "transit_address": self.settings.wallet_transit_address,
            "sweep_configured": self.settings.wallet_sweep_configured,
            "automatic_rotation_configured": self.settings.wallet_rotation_configured,
            "operation_running": operation_running,
            "operation": operation,
        }
