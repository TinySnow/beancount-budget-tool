"""一次计算中的可变账本状态。

把原先散落在 compute 和各个 _apply_* 函数参数里的字典收在一起，
后续交易处理器只需要接收 `(transaction, config, state)`。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .model import (
    FlowBookEvent,
    FlowEvent,
    SecurityLotEvent,
    Source,
    TransferMismatch,
)


@dataclass
class EngineState:
    balances: dict[tuple[str, str, str], Decimal]
    actual: dict[tuple[str, str], Decimal]
    unbudgeted: dict[tuple[str, str], Decimal]
    expenses: dict[tuple[str, str], Decimal]
    tracking: dict[tuple[str, str], Decimal]
    debts: dict[tuple[str, str], Decimal]
    debt_totals: dict[str, Decimal]
    events: list[FlowEvent]
    mismatches: list[TransferMismatch]
    allocation_events: list[tuple[date, str, str, Decimal]]
    book: dict[tuple[str, str, str], Decimal]
    flow_events: list[FlowBookEvent]
    holdings: dict[tuple[str, str, str, str, date, Decimal], tuple[Decimal, Decimal]]
    realized: dict[tuple[str, str, str, str], Decimal]
    security_events: list[SecurityLotEvent]
    conversion_contracts: dict[tuple[str, ...], ConversionContract]


@dataclass(frozen=True)
class ConversionContract:
    """一笔本金保全转换的买入侧合同。"""

    key: tuple[str, ...]
    symbol: str
    holding_parts: tuple[
        tuple[tuple[str, str, str, str, date, Decimal], Decimal], ...
    ]
    principal: tuple[tuple[str, Decimal], ...]
    fee_fund: str
    interest_fund: str


@dataclass(frozen=True)
class BalanceTrace:
    """一笔交易造成的账户用途余额变动，用于查询流水。"""

    date: date
    account: str
    subject: str
    currency: str
    amount: Decimal
    source: Source | None
    description: str


class TraceBalances(dict):
    """可选的余额追踪字典；只在查询时启用。"""

    def __init__(self, records: list[BalanceTrace]) -> None:
        super().__init__()
        self.records = records
        self.enabled = False
        self.current_date: date | None = None
        self.current_source: Source | None = None
        self.current_description = ""

    def __missing__(self, key):
        return Decimal("0")

    def set_context(
        self, day: date, source: Source | None, description: str
    ) -> None:
        self.current_date = day
        self.current_source = source
        self.current_description = description

    def __setitem__(self, key, value) -> None:
        old = self.get(key, Decimal("0"))
        super().__setitem__(key, value)
        if not self.enabled or self.current_date is None:
            return
        delta = value - old
        if delta == 0:
            return
        account, subject, currency = key
        self.records.append(
            BalanceTrace(
                date=self.current_date,
                account=account,
                subject=subject,
                currency=currency,
                amount=delta,
                source=self.current_source,
                description=self.current_description,
            )
        )
