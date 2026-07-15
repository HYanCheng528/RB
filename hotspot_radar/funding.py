from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Iterable


NATIVE_TRANSFER_GAS = 25_000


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
    expected_source = (
        source.balance_wei - sum(item.value_wei for item in transfers) - total_fee
    )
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
