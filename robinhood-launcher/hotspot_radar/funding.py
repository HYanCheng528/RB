from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Iterable


NATIVE_TRANSFER_GAS = 25_000
# Robinhood estimates a plain native transfer above the Ethereum 21k baseline.
EOA_NATIVE_TRANSFER_GAS = 25_000


class FundingError(RuntimeError):
    pass


@dataclass(frozen=True)
class WalletBalance:
    slot: str
    address: str
    balance_wei: int


@dataclass(frozen=True)
class NativeTransfer:
    slot: str
    address: str
    value_wei: int
    nonce: int


@dataclass(frozen=True)
class EqualizationPlan:
    chain_id: int
    source_slot: str
    source_address: str
    source_balance_wei: int
    gas_price_wei: int
    gas_limit: int
    target_balance_wei: int
    expected_source_balance_wei: int
    expected_total_fee_wei: int
    transfers: tuple[NativeTransfer, ...]

    def public_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class PooledNativeTransfer:
    source_slot: str
    source_address: str
    destination_slot: str
    destination_address: str
    value_wei: int
    nonce: int


@dataclass(frozen=True)
class PooledEqualizationPlan:
    chain_id: int
    hub_slot: str
    hub_address: str
    gas_price_wei: int
    gas_limit: int
    target_balance_wei: int
    expected_total_fee_wei: int
    expected_final_balances: tuple[WalletBalance, ...]
    transfers: tuple[PooledNativeTransfer, ...]

    def public_dict(self) -> dict[str, object]:
        return asdict(self)


def equalization_plan(
    balances: Iterable[WalletBalance],
    *,
    source_slot: str,
    source_nonce: int,
    chain_id: int,
    gas_price_wei: int,
    gas_limit: int = NATIVE_TRANSFER_GAS,
) -> EqualizationPlan:
    rows = tuple(balances)
    if len(rows) < 2:
        raise FundingError("at least two wallets are required")
    if gas_price_wei <= 0 or gas_limit < 21_000:
        raise FundingError("invalid native-transfer gas settings")
    source = next((item for item in rows if item.slot == source_slot), None)
    if source is None:
        raise FundingError(f"source wallet does not exist: {source_slot}")
    if len({item.slot for item in rows}) != len(rows):
        raise FundingError("wallet slots must be unique")
    if len({item.address.lower() for item in rows}) != len(rows):
        raise FundingError("wallet addresses must be unique")
    if any(item.balance_wei < 0 for item in rows):
        raise FundingError("wallet balances cannot be negative")

    recipients = tuple(item for item in rows if item.slot != source_slot)
    total_balance = sum(item.balance_wei for item in rows)
    fee_per_transfer = gas_price_wei * gas_limit
    transfer_count = len(recipients)
    for _ in range(len(rows) + 1):
        distributable = total_balance - fee_per_transfer * transfer_count
        if distributable <= 0:
            raise FundingError("source balance does not cover equalization gas")
        target = distributable // len(rows)
        next_count = sum(item.balance_wei < target for item in recipients)
        if next_count == transfer_count:
            break
        transfer_count = next_count
    else:
        raise FundingError("equalization plan did not converge")

    if any(item.balance_wei > target for item in recipients):
        raise FundingError(
            "source-only equalization cannot reduce an overfunded recipient"
        )
    transfers = tuple(
        NativeTransfer(
            slot=item.slot,
            address=item.address,
            value_wei=target - item.balance_wei,
            nonce=source_nonce + index,
        )
        for index, item in enumerate(
            (item for item in recipients if item.balance_wei < target)
        )
    )
    total_fee = fee_per_transfer * len(transfers)
    expected_source = source.balance_wei - sum(
        item.value_wei for item in transfers
    ) - total_fee
    if expected_source < target:
        raise FundingError("source wallet cannot reach the target after gas")
    return EqualizationPlan(
        chain_id=chain_id,
        source_slot=source.slot,
        source_address=source.address,
        source_balance_wei=source.balance_wei,
        gas_price_wei=gas_price_wei,
        gas_limit=gas_limit,
        target_balance_wei=target,
        expected_source_balance_wei=expected_source,
        expected_total_fee_wei=total_fee,
        transfers=transfers,
    )


def pooled_equalization_plan(
    balances: Iterable[WalletBalance],
    *,
    source_nonces: dict[str, int],
    chain_id: int,
    gas_price_wei: int,
    gas_limit: int = EOA_NATIVE_TRANSFER_GAS,
    hub_slot: str = "",
) -> PooledEqualizationPlan:
    """Equalize a wallet pool through its richest wallet as a temporary hub."""

    rows = tuple(balances)
    if len(rows) < 2:
        raise FundingError("at least two wallets are required")
    if chain_id <= 0 or gas_price_wei <= 0 or gas_limit < 21_000:
        raise FundingError("invalid pooled equalization settings")
    if len({item.slot for item in rows}) != len(rows):
        raise FundingError("wallet slots must be unique")
    if len({item.address.lower() for item in rows}) != len(rows):
        raise FundingError("wallet addresses must be unique")
    if any(item.balance_wei < 0 for item in rows):
        raise FundingError("wallet balances cannot be negative")
    if any(int(source_nonces.get(item.slot, -1)) < 0 for item in rows):
        raise FundingError("every wallet needs a pending nonce")

    if hub_slot:
        hub = next((item for item in rows if item.slot == hub_slot), None)
        if hub is None:
            raise FundingError(f"hub wallet does not exist: {hub_slot}")
    else:
        hub = max(rows, key=lambda item: (item.balance_wei, item.slot))

    total_balance = sum(item.balance_wei for item in rows)
    fee_per_transfer = gas_price_wei * gas_limit
    target = 0
    donors: tuple[WalletBalance, ...] = ()
    recipients: tuple[WalletBalance, ...] = ()
    max_transfers = 2 * (len(rows) - 1)
    for transfer_count in range(max_transfers + 1):
        distributable = total_balance - fee_per_transfer * transfer_count
        if distributable <= 0:
            continue
        candidate_target = distributable // len(rows)
        candidate_donors = tuple(
            item
            for item in rows
            if item.slot != hub.slot
            and item.balance_wei > candidate_target + fee_per_transfer
        )
        candidate_recipients = tuple(
            item
            for item in rows
            if item.slot != hub.slot and item.balance_wei < candidate_target
        )
        stranded = tuple(
            item
            for item in rows
            if item.slot != hub.slot
            and candidate_target < item.balance_wei <= candidate_target + fee_per_transfer
        )
        if (
            len(candidate_donors) + len(candidate_recipients) == transfer_count
            and not stranded
        ):
            target = candidate_target
            donors = candidate_donors
            recipients = candidate_recipients
            break
    else:
        raise FundingError("pooled equalization plan did not converge")

    transfers: list[PooledNativeTransfer] = []
    for item in donors:
        value = item.balance_wei - target - fee_per_transfer
        if value <= 0:
            raise FundingError(f"invalid donor value for {item.slot}")
        transfers.append(
            PooledNativeTransfer(
                source_slot=item.slot,
                source_address=item.address,
                destination_slot=hub.slot,
                destination_address=hub.address,
                value_wei=value,
                nonce=int(source_nonces[item.slot]),
            )
        )

    hub_nonce = int(source_nonces[hub.slot])
    for index, item in enumerate(recipients):
        transfers.append(
            PooledNativeTransfer(
                source_slot=hub.slot,
                source_address=hub.address,
                destination_slot=item.slot,
                destination_address=item.address,
                value_wei=target - item.balance_wei,
                nonce=hub_nonce + index,
            )
        )

    expected = {item.slot: item.balance_wei for item in rows}
    for transfer in transfers:
        expected[transfer.source_slot] -= transfer.value_wei + fee_per_transfer
        expected[transfer.destination_slot] += transfer.value_wei
        if expected[transfer.source_slot] < 0:
            raise FundingError(
                f"{transfer.source_slot} cannot fund the pooled equalization plan"
            )
    final_balances = tuple(
        WalletBalance(item.slot, item.address, expected[item.slot])
        for item in rows
    )
    if any(
        item.balance_wei != target
        for item in final_balances
        if item.slot != hub.slot
    ):
        raise FundingError("pooled equalization produced unequal recipients")
    if not target <= expected[hub.slot] < target + len(rows):
        raise FundingError("pooled equalization produced an invalid hub balance")

    return PooledEqualizationPlan(
        chain_id=chain_id,
        hub_slot=hub.slot,
        hub_address=hub.address,
        gas_price_wei=gas_price_wei,
        gas_limit=gas_limit,
        target_balance_wei=target,
        expected_total_fee_wei=fee_per_transfer * len(transfers),
        expected_final_balances=final_balances,
        transfers=tuple(transfers),
    )
