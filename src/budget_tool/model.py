"""里程碑 1 的最小数据模型。

这里只放跨模块共享的只读数据；规则和计算不写在这个文件里。
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path


@dataclass(frozen=True)
class Source:
    """账本或配置文件中的一个位置，用于错误定位和下钻。"""

    file: str
    line: int

    def __str__(self) -> str:
        return f"{self.file}:{self.line}" if self.line > 0 else self.file


@dataclass(frozen=True)
class Slice:
    """标签里的一项：名称 + 正数金额；方向由分录金额的符号决定。"""

    name: str
    amount: Decimal


@dataclass(frozen=True)
class TrackingSlice:
    """tracking 专题的一项：名称 + 可选金额。

    没有写金额时 amount 为 None，表示取该分录的会计金额；显式金额必须
    不大于分录金额。多个 tracking 专题可以重叠，不要求和等于分录金额。
    """

    name: str
    amount: Decimal | None = None


@dataclass(frozen=True)
class AccountRule:
    """`config.yml` 中按账户覆盖的默认值。"""

    fund: str | None = None
    dibs: str | None = None
    debs: str | None = None
    payable: bool = True
    kind: str = "balance"
    auto_draw: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConversionRule:
    """本金保全型资产转换，例如国债逆回购。"""

    symbols: tuple[str, ...]
    match: tuple[str, ...]
    fee_fund: str
    interest_fund: str
    start: date | None = None


@dataclass(frozen=True)
class Config:
    """结构化配置。里程碑 1 只读取主流程需要的字段。"""

    path: Path
    ledger: Path
    budgets: Path
    cutover: date
    income_purpose: str
    expense_purpose: str
    expense_category: str
    income_category: str
    cycle_mode: str
    currency: str
    accounts: dict[str, AccountRule]
    opening: dict[tuple[str, str, str], Decimal]
    conversions: tuple[ConversionRule, ...] = ()
    debug: bool = False
    cache_enabled: bool = False
    cache_dir: Path | None = None


@dataclass(frozen=True)
class Target:
    """计划值：真实金额、未决定（null）或明确不考核。"""

    kind: str
    amount: Decimal | None = None


@dataclass(frozen=True)
class PeriodRule:
    """budget.yml 的一条计划条目，source 指向实际文件和行号。"""

    key: str
    date: date
    is_month: bool
    allocation: dict[str, Target]
    expense: dict[str, Target]
    source: Source | None = None


@dataclass(frozen=True)
class Plan:
    """内容化配置：预声明用途与按日期排序的计划条目。"""

    path: Path
    purposes: tuple[str, ...]
    rules: tuple[PeriodRule, ...]


@dataclass(frozen=True)
class BalanceRow:
    """某个账户、某个用途、某个币种的期末余额。"""

    account: str
    subject: str
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class ExpenseRow:
    """某个消费类别在报告期内的净额。"""

    subject: str
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class TrackingRow:
    """某个追踪专题在报告期内的净额。"""

    name: str
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class DebtRow:
    """某个负债科目在报告期末的责任余额。"""

    subject: str
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class UnbudgetedRow:
    """某个账户里没有进入预算系统的余额。"""

    account: str
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class SecurityHoldingRow:
    """证券持仓，按成本列示，不做市值估值。"""

    account: str
    symbol: str
    fund: str
    currency: str
    quantity: Decimal
    cost: Decimal
    cost_unit: Decimal


@dataclass(frozen=True)
class SecurityRealizedRow:
    """证券已实现盈亏，正数是收益，负数是亏损。"""

    account: str
    symbol: str
    fund: str
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class SecurityLotEvent:
    """证券成本批次的一笔变动，供批次查询复用同一套计算。

    `quantity` 为正表示取得（买入、拆分增加、转换买入），为负表示减少
    （卖出、拆分减少、转换到期）。`cost_total` 是这次变动对应的成本金额，
    始终为正；`realized` 只在卖出和到期结息时给出已实现盈亏。
    """

    date: date
    kind: str
    account: str
    symbol: str
    fund: str
    currency: str
    quantity: Decimal
    cost_unit: Decimal
    cost_total: Decimal
    lot_date: date
    price_unit: Decimal | None = None
    proceeds: Decimal | None = None
    fee: Decimal = Decimal("0")
    realized: Decimal = Decimal("0")
    source: Source | None = None
    description: str = ""


@dataclass(frozen=True)
class TransferMismatch:
    """跨账户资产转移两侧用途分布不一致的记录。"""

    date: date
    from_account: str
    to_account: str
    currency: str
    amount: Decimal
    from_slices: tuple[Slice, ...]
    to_slices: tuple[Slice, ...]
    source: Source


@dataclass(frozen=True)
class FlowBookRow:
    """流水账户的累计账面。"""

    account: str
    subject: str
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class FlowBookEvent:
    """一笔流水账户的申购或赎回。"""

    date: date
    account: str
    subject: str
    currency: str
    kind: str
    amount: Decimal
    source: Source | None = None
    description: str = ""


@dataclass(frozen=True)
class FlowEvent:
    """按日期记录的报告事件，用于按周期切片。"""

    date: date
    kind: str
    subject: str
    currency: str
    amount: Decimal
    source: Source | None = None


@dataclass(frozen=True)
class CapInfo:
    """限额周期；end 为 None 表示周期还没结束。"""

    start: date
    end: date | None


@dataclass(frozen=True)
class AllocationRow:
    """一个增值目标在某自然月的计划、实际、差额和期末余额。"""

    subject: str
    currency: str
    plan: Decimal | None
    actual: Decimal
    difference: Decimal | None
    balance: Decimal
    status: str
    month: str = ""


@dataclass(frozen=True)
class LimitRow:
    """一个限额目标的计划、实际和最多可花。"""

    subject: str
    currency: str
    plan: Decimal | None
    spent: Decimal
    theoretical: Decimal | None
    actual: Decimal
    max_spendable: Decimal | None
    carryover: Decimal
    overspend: Decimal
    cash_shortfall: Decimal
    status: str


@dataclass(frozen=True)
class Issue:
    """一条待审问题，固定包含四段说明。"""

    code: str
    at: Source | None
    problem: str
    evidence: str
    fix: str
    after: str
    details: tuple[str, ...] = ()


@dataclass(frozen=True)
class RangeMovementRow:
    """区间报告里一个用途的期初、区间净划拨和期末余额。"""

    subject: str
    currency: str
    opening: Decimal
    closing: Decimal
    net_allocation: Decimal


@dataclass(frozen=True)
class BalanceWarning:
    """交易把某个用途余额花成负数时的报告警告。

    记录交易前余额、本次变动和缺口，以及同账户其他用途、其他账户同名
    用途在交易前的可用余额，供报告给出可执行的划转建议。
    """

    date: date
    source: Source | None
    description: str
    account: str
    subject: str
    currency: str
    before: Decimal
    change: Decimal
    after: Decimal
    gap: Decimal
    same_account: tuple[tuple[str, Decimal], ...]
    other_accounts: tuple[tuple[str, Decimal], ...]


@dataclass(frozen=True)
class Analysis:
    """一次计算的完整结果。

    待审时 `balances` 为空：只要存在待审，就不输出任何报告数字。
    """

    status: str
    config: Config
    plan: Plan
    period_start: date
    period_end: date
    as_of: date
    balances: tuple[BalanceRow, ...]
    expenses: tuple[ExpenseRow, ...]
    tracking: tuple[TrackingRow, ...]
    debts: tuple[DebtRow, ...]
    unbudgeted: tuple[UnbudgetedRow, ...]
    events: tuple[FlowEvent, ...]
    flow_books: tuple[FlowBookRow, ...]
    flow_events: tuple[FlowBookEvent, ...]
    transfer_mismatches: tuple[TransferMismatch, ...]
    securities: tuple[SecurityHoldingRow, ...]
    securities_realized: tuple[SecurityRealizedRow, ...]
    cap: CapInfo | None
    limits: tuple[LimitRow, ...]
    allocations: tuple[AllocationRow, ...]
    income_default: Decimal
    expense_default: Decimal
    debt_borrowed: Decimal
    debt_repaid: Decimal
    issues: tuple[Issue, ...]
    mode: str = "month"
    warnings: tuple[BalanceWarning, ...] = ()
    securities_lots: tuple[SecurityLotEvent, ...] = ()
    range_movements: tuple[RangeMovementRow, ...] = ()
