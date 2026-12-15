"""预算统计事实的投影层：从账本分录派生收入、消费、负债变动。

设计原则（见决策记录）：

- **按分录投影，不按交易形态记账**。报告需要的收入、消费、借入、还债只取决于
  单条分录的会计科目根、分录符号和标签，与“这笔交易是工资、刷卡还是差旅报销”
  无关。把这条规则集中在这里，任何交易形态都不会再漏记统计。
- 只读账本、不重算金额：金额直接取 Beancount 解析后的分录数量（原币单位），
  不重做订正、成本批次或汇率折算。
- 交易形态处理器只负责资产/用途余额、证券持仓、流水账面和 allocation；
  收入/消费/负债统计统一由本模块写入。

语义选择（用户已确认）：

1. 负债增加一律计入「借入」，包括刷卡消费产生的负债；负债减少计入「还债」。
2. 同日借入又还清不抵消，按逐笔 gross 记录。
3. 证券、基金的已实现收益通过 Income 分录并入收入统计。

`budget: "-"` 的分录不进入预算统计；负债的 `budget: "-"` 也不记借入/还债。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .errors import RuleError
from .ledger import Transaction
from .legs import Leg, _full, _is_boundary, _signed
from .model import FlowEvent, Source
from .state import EngineState


@dataclass(frozen=True)
class BudgetFact:
    """一条可用于报告统计的预算事实。

    `amount` 已带方向：
    - `income`：正数是收入，负数是收入冲回；
    - `expense`：正数是消费，负数是退款；
    - `debt_borrowed` / `debt_repaid`：始终为正数，方向由 kind 表示；
    - `tracking`：正数是支出，负数是退款；显式金额按分录方向带符号。
    """

    kind: str
    date: date
    source: Source
    subject: str
    currency: str
    amount: Decimal
    is_default: bool = False


def derive_facts(
    transaction: Transaction, legs: list[Leg], config
) -> tuple[BudgetFact, ...]:
    """从一条交易的所有分录派生预算事实。

    只处理 Income / Expenses / Liabilities 分录；Assets 腿的用途余额由交易
    形态处理器负责，不在本模块重复计算。
    """

    facts: list[BudgetFact] = []
    for leg in legs:
        if leg.root == "Income":
            _derive_income(transaction, leg, config, facts)
        elif leg.root == "Expenses":
            _derive_expense(transaction, leg, config, facts)
        elif leg.root == "Liabilities":
            _derive_liability(transaction, leg, config, facts)
    return tuple(facts)


def _fact(
    kind: str,
    transaction: Transaction,
    subject: str,
    currency: str,
    amount: Decimal,
    *,
    is_default: bool = False,
) -> BudgetFact:
    return BudgetFact(
        kind=kind,
        date=transaction.date,
        source=transaction.source,
        subject=subject,
        currency=currency,
        amount=amount,
        is_default=is_default,
    )


def _derive_income(
    transaction: Transaction,
    leg: Leg,
    config,
    facts: list[BudgetFact],
) -> None:
    """收入：金额取 -分录金额，收入冲回自然为负。"""

    slices = leg.explicit or _full(config.income_category, leg.number)
    if _is_boundary(slices):
        return
    is_default = leg.explicit is None
    for item, signed in zip(slices, _signed(slices, leg.number)):
        amount = -signed
        if amount == 0:
            continue
        facts.append(
            _fact(
                "income",
                transaction,
                item.name,
                leg.currency,
                amount,
                is_default=is_default,
            )
        )


def _derive_expense(
    transaction: Transaction,
    leg: Leg,
    config,
    facts: list[BudgetFact],
) -> None:
    """消费：金额取分录金额（退款为负）；tracking 只统计、不影响预算科目。"""

    slices = leg.explicit or _full(config.expense_category, leg.number)
    if not _is_boundary(slices):
        is_default = leg.explicit is None
        for item, signed in zip(slices, _signed(slices, leg.number)):
            if signed == 0:
                continue
            facts.append(
                _fact(
                    "expense",
                    transaction,
                    item.name,
                    leg.currency,
                    signed,
                    is_default=is_default,
                )
            )
    for item in leg.tracking:
        if item.amount is None:
            # 只写名字：默认取该分录的会计金额（方向随分录符号）。
            amount = leg.number
        else:
            sign = Decimal("1") if leg.number >= 0 else Decimal("-1")
            amount = item.amount * sign
        if amount != 0:
            facts.append(
                _fact("tracking", transaction, item.name, leg.currency, amount)
            )


def _derive_liability(
    transaction: Transaction,
    leg: Leg,
    config,
    facts: list[BudgetFact],
) -> None:
    """负债：责任增加记借入，减少记还债；不抵消同日借还。"""

    slices = leg.explicit or _full(config.expense_category, leg.number)
    if _is_boundary(slices):
        return
    for item, signed in zip(slices, _signed(slices, leg.number)):
        delta = -signed
        if delta == 0:
            continue
        if delta > 0:
            facts.append(
                _fact("debt_borrowed", transaction, item.name, leg.currency, delta)
            )
        else:
            facts.append(
                _fact("debt_repaid", transaction, item.name, leg.currency, -delta)
            )


def commit_facts(facts: tuple[BudgetFact, ...], config, state: EngineState) -> None:
    """把预算事实写入引擎状态；统计规则只在这里实现一次。"""

    for fact in facts:
        if fact.kind == "income":
            _commit_income(fact, config, state)
        elif fact.kind == "expense":
            _commit_expense(fact, config, state)
        elif fact.kind == "tracking":
            state.tracking[(fact.subject, fact.currency)] += fact.amount
            state.events.append(
                FlowEvent(
                    fact.date,
                    "tracking",
                    fact.subject,
                    fact.currency,
                    fact.amount,
                    fact.source,
                )
            )
        elif fact.kind in {"debt_borrowed", "debt_repaid"}:
            _commit_debt(fact, state)
        else:  # pragma: no cover - 防御未知 kind
            raise ValueError(f"未知预算事实类型：{fact.kind}")


def _commit_income(fact: BudgetFact, config, state: EngineState) -> None:
    state.events.append(
        FlowEvent(
            fact.date,
            "income",
            fact.subject,
            fact.currency,
            fact.amount,
            fact.source,
        )
    )
    if fact.is_default:
        state.events.append(
            FlowEvent(
                fact.date,
                "income_default",
                config.income_category,
                fact.currency,
                fact.amount,
                fact.source,
            )
        )


def _commit_expense(fact: BudgetFact, config, state: EngineState) -> None:
    state.expenses[(fact.subject, fact.currency)] += fact.amount
    state.events.append(
        FlowEvent(
            fact.date,
            "expense",
            fact.subject,
            fact.currency,
            fact.amount,
            fact.source,
        )
    )
    if fact.is_default:
        state.events.append(
            FlowEvent(
                fact.date,
                "expense_default",
                config.expense_category,
                fact.currency,
                fact.amount,
                fact.source,
            )
        )


def _commit_debt(fact: BudgetFact, state: EngineState) -> None:
    """更新责任余额、借入/还债合计和事件，并做超额还款校验。"""

    delta = fact.amount if fact.kind == "debt_borrowed" else -fact.amount
    key = (fact.subject, fact.currency)
    current = state.debts.get(key, Decimal("0"))
    new_balance = current + delta
    if new_balance < 0:
        available = [
            subject
            for (subject, currency), value in state.debts.items()
            if currency == fact.currency and value > 0
        ]
        if available:
            hint = "、".join(sorted(available))
            raise RuleError(
                "DEBT_OVERPAID",
                f"还款后 `{fact.subject}` 责任余额会变成 {new_balance}",
                f"把这笔还款的 budget 改成原来借款的负债科目（当前有余额：{hint}）",
            )
        # 没有其他未还负债时，负数负债按“溢缴款/预付”如实记录。
    state.debts[key] = new_balance

    if delta > 0:
        state.debt_totals["borrowed"] += delta
        state.events.append(
            FlowEvent(
                fact.date,
                "debt_borrowed",
                fact.subject,
                fact.currency,
                delta,
                fact.source,
            )
        )
    elif delta < 0:
        state.debt_totals["repaid"] += -delta
        state.events.append(
            FlowEvent(
                fact.date,
                "debt_repaid",
                fact.subject,
                fact.currency,
                -delta,
                fact.source,
            )
        )
