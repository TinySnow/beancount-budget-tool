"""限额与增值目标计算。"""

from __future__ import annotations


from collections import defaultdict
from datetime import date
from decimal import Decimal

from .model import AllocationRow, FlowEvent, Issue, LimitRow, Source
from .periods import CapPeriod, allocation_targets, expense_targets


def _debs_cash(
    balances: dict[tuple[str, str, str], Decimal], config
) -> Decimal:
    """默认支出用途在可支付账户里的现金。"""

    totals: dict[str, Decimal] = defaultdict(Decimal)
    for (account, subject, currency), amount in balances.items():
        if currency != config.currency:
            continue
        rule = config.accounts.get(account)
        if rule is not None and not rule.payable:
            continue
        totals[subject] += amount
    total = totals.get(config.expense_purpose, Decimal("0"))
    protected_shortfall = sum(
        (amount for subject, amount in totals.items() if subject != config.expense_purpose and amount < 0),
        Decimal("0"),
    )
    return total + protected_shortfall


def _category_spent(
    events: list[FlowEvent],
    subject: str,
    currency: str,
    start: date,
    as_of: date,
) -> Decimal:
    """某类别（含子类）在一个窗口内的净消费。"""

    return sum(
        (
            event.amount
            for event in events
            if event.kind == "expense"
            and event.currency == currency
            and start <= event.date <= as_of
            and (event.subject == subject or event.subject.startswith(subject + "."))
        ),
        Decimal("0"),
    )


def _limit_rows(
    plan,
    cap: CapPeriod,
    as_of: date,
    events: list[FlowEvent],
    config,
    balances: dict[tuple[str, str, str], Decimal],
    debs_now: Decimal,
    debs_start: Decimal,
) -> tuple[tuple[LimitRow, ...], tuple[Issue, ...]]:
    """按当前周期生成限额五列；null 目标和用途目标先待审。"""

    targets = expense_targets(plan, cap.start)
    fund_subjects = {subject for (_account, subject, _currency) in balances}
    categories = {event.subject for event in events if event.kind == "expense"}
    rows: list[LimitRow] = []
    issues: list[Issue] = []
    at = Source(str(config.path), 0)

    for subject, target in sorted(targets.items()):
        if target.kind == "null":
            issues.append(
                Issue(
                    code="TARGET_NULL",
                    at=at,
                    problem="这个限额目标写了 null，还没决定",
                    evidence=f"`expense_targets.{subject}` 是 null",
                    fix=f"把 `{subject}` 改成金额，或改成 `not_assessed`",
                    after="确定后即可计算最多可花",
                )
            )
            continue
        is_category = subject in categories or any(
            name.startswith(subject + ".") for name in categories
        )
        if subject in fund_subjects and not is_category:
            issues.append(
                Issue(
                    code="TARGET_PURPOSE_UNSUPPORTED",
                    at=at,
                    problem="当前小步只支持给消费类别设限额，还不支持给用途设限额",
                    evidence=f"`expense_targets.{subject}` 指向的是用途",
                    fix=f"先给对应的消费类别设上限，或等用途限额这一小步",
                    after="用途限额实现后可计算",
                )
            )
            continue

        spent = _category_spent(events, subject, config.currency, cap.start, as_of)
        carryover = debs_start
        if target.kind == "not_assessed":
            rows.append(
                LimitRow(
                    subject=subject,
                    currency=config.currency,
                    plan=None,
                    spent=spent,
                    theoretical=None,
                    actual=debs_now,
                    max_spendable=None,
                    carryover=carryover,
                    overspend=Decimal("0"),
                    cash_shortfall=Decimal("0"),
                    status="不考核",
                )
            )
            continue

        plan_amount = target.amount or Decimal("0")
        theoretical = plan_amount - spent
        max_spendable = min(theoretical, debs_now)
        overspend = max(Decimal("0"), -theoretical)
        cash_shortfall = max(Decimal("0"), -debs_now)
        if overspend > 0:
            status = "超支"
        elif cash_shortfall > 0:
            status = "现金缺口"
        else:
            status = "正常"
        rows.append(
            LimitRow(
                subject=subject,
                currency=config.currency,
                plan=plan_amount,
                spent=spent,
                theoretical=theoretical,
                actual=debs_now,
                max_spendable=max_spendable,
                carryover=carryover,
                overspend=overspend,
                cash_shortfall=cash_shortfall,
                status=status,
            )
        )
    return tuple(rows), tuple(issues)


def _subject_totals(
    balances: dict[tuple[str, str, str], Decimal], currency: str
) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for (_account, subject, item_currency), amount in balances.items():
        if item_currency == currency:
            totals[subject] += amount
    return dict(totals)


def _allocation_rows(
    plan,
    month_start: date,
    month_label: str,
    start_balances: dict[tuple[str, str, str], Decimal],
    end_balances: dict[tuple[str, str, str], Decimal],
    config,
    adjustments: dict[tuple[str, str], Decimal] | None = None,
) -> tuple[tuple[AllocationRow, ...], tuple[Issue, ...]]:
    """按自然月给出增值目标的计划、实际、差额和期末余额。"""

    targets = allocation_targets(plan, month_start.year, month_start.month)
    start_totals = _subject_totals(start_balances, config.currency)
    end_totals = _subject_totals(end_balances, config.currency)
    declared = set(plan.purposes)
    rows: list[AllocationRow] = []
    issues: list[Issue] = []
    at = Source(str(config.path), 0)

    for subject, target in sorted(targets.items()):
        if target.kind == "null":
            issues.append(
                Issue(
                    code="ALLOCATION_TARGET_NULL",
                    at=at,
                    problem="这个增值目标写了 null，还没决定",
                    evidence=f"`allocation_targets.{subject}` 是 null",
                    fix=f"把 `{subject}` 改成金额，或改成 `not_assessed`",
                    after="确定后即可计算差额",
                )
            )
            continue
        actual = end_totals.get(subject, Decimal("0")) - start_totals.get(
            subject, Decimal("0")
        )
        if adjustments is not None:
            actual += adjustments.get((subject, config.currency), Decimal("0"))
        balance = end_totals.get(subject, Decimal("0"))
        if target.kind == "not_assessed":
            rows.append(
                AllocationRow(
                    subject=subject,
                    currency=config.currency,
                    plan=None,
                    actual=actual,
                    difference=None,
                    balance=balance,
                    status="不考核",
                    month=month_label,
                )
            )
            continue
        plan_amount = target.amount or Decimal("0")
        difference = actual - plan_amount
        status = "达标" if difference >= 0 else "未达标"
        if (
            subject not in start_totals
            and subject not in end_totals
            and subject not in declared
        ):
            status = "科目未出现"
        # 「差额为负」和「余额为负」是两件事：后者说明这份存款已经花掉。
        if balance < 0:
            status += "；存款已花光"
        rows.append(
            AllocationRow(
                subject=subject,
                currency=config.currency,
                plan=plan_amount,
                actual=actual,
                difference=difference,
                balance=balance,
                status=status,
                month=month_label,
            )
        )
    return tuple(rows), tuple(issues)


