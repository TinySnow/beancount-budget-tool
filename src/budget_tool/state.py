"""一次计算中的可变账本状态。

把原先散落在 compute 和各个 _apply_* 函数参数里的字典收在一起，
后续交易处理器只需要接收 `(transaction, config, state)`。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .model import FlowBookEvent, FlowEvent, TransferMismatch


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
