"""一次计算中的可变账本状态。

把原先散落在 compute 和各个 _apply_* 函数参数里的字典收在一起，
后续交易处理器只需要接收 `(transaction, config, state)`。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .model import (
    BalanceWarning,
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
    """预算余额字典，兼做两件事：

    - 可选流水追踪：查询时把每次变动记成 `BalanceTrace`；
    - 负余额警告：每笔交易前快照改动过的账户/用途，交易结束后找出
      「交易前非负、交易后为负」的用途，记录缺口和交易前可用余额。

    警告快照只覆盖本笔交易真正改动的账户，其他账户同一用途用当前余额
    代替（它们没有被本笔交易改动，因此等价于交易前余额）。
    """

    def __init__(self, records: list[BalanceTrace]) -> None:
        super().__init__()
        self.records = records
        self.enabled = False
        self.current_date: date | None = None
        self.current_source: Source | None = None
        self.current_description = ""
        # 账户+币种 -> 出现过的用途集合，用于交易前快照和可选划转来源。
        self.index: dict[tuple[str, str], set[str]] = {}
        # 当前交易开始前，被改动账户里各用途的余额。
        self.pre: dict[tuple[str, str, str], Decimal] = {}
        # 当前交易改动过的余额键。
        self.changed: dict[tuple[str, str, str], None] = {}
        self.in_transaction = False

    def __missing__(self, key):
        return Decimal("0")

    def set_context(
        self, day: date, source: Source | None, description: str
    ) -> None:
        self.current_date = day
        self.current_source = source
        self.current_description = description

    def begin_transaction(
        self, day: date, source: Source | None, description: str
    ) -> None:
        """开始一笔交易：设置上下文并清空本次改动记录。"""

        self.set_context(day, source, description)
        self.in_transaction = True
        self.pre.clear()
        self.changed.clear()

    def __setitem__(self, key, value) -> None:
        old = self.get(key, Decimal("0"))
        account, subject, currency = key
        self.index.setdefault((account, currency), set()).add(subject)
        if self.in_transaction and key not in self.pre:
            # 在第一次改动前，把该账户同币种的所有用途余额快照下来。
            for other in self.index[(account, currency)]:
                other_key = (account, other, currency)
                self.pre.setdefault(other_key, self.get(other_key, Decimal("0")))
            self.pre.setdefault(key, old)
        if self.in_transaction:
            self.changed[key] = None
        super().__setitem__(key, value)
        if not self.enabled or self.current_date is None:
            return
        delta = value - old
        if delta == 0:
            return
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

    def collect_warnings(self, transaction) -> list[BalanceWarning]:
        """结束当前交易，返回本笔交易造成的负余额警告。"""

        self.in_transaction = False
        if not self.changed:
            return []
        result: list[BalanceWarning] = []
        for key in self.changed:
            account, subject, currency = key
            after = self.get(key, Decimal("0"))
            before = self.pre.get(key, Decimal("0"))
            if not (after < 0 and before >= 0):
                continue
            gap = -after
            same_account = tuple(
                sorted(
                    (
                        (other, amount)
                        for other in self.index.get((account, currency), set())
                        if other != subject
                        for amount in (
                            self.pre.get(
                                (account, other, currency),
                                self.get((account, other, currency), Decimal("0")),
                            ),
                        )
                        if amount > 0
                    ),
                    key=lambda item: (-item[1], item[0]),
                )
            )
            other_accounts = tuple(
                sorted(
                    (
                        (other_account, amount)
                        for (other_account, other_currency), subjects in self.index.items()
                        if other_currency == currency
                        and subject in subjects
                        and other_account != account
                        for amount in (
                            self.pre.get(
                                (other_account, subject, currency),
                                self.get(
                                    (other_account, subject, currency), Decimal("0")
                                ),
                            ),
                        )
                        if amount > 0
                    ),
                    key=lambda item: (-item[1], item[0]),
                )
            )
            result.append(
                BalanceWarning(
                    date=transaction.date,
                    source=transaction.source,
                    description=f"{transaction.payee} {transaction.narration}".strip(),
                    account=account,
                    subject=subject,
                    currency=currency,
                    before=before,
                    change=after - before,
                    after=after,
                    gap=gap,
                    same_account=same_account,
                    other_accounts=other_accounts,
                )
            )
        return result
