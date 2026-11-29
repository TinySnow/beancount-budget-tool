"""把 `Analysis` 导出成稳定的 JSON，供月报对比和外部消费。"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from .model import Analysis


def _amount(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value, "f")


def analysis_to_dict(analysis: Analysis) -> dict:
    purpose_balances: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for row in analysis.balances:
        purpose_balances[(row.subject, row.currency)] += row.amount

    return {
        "tool": "beancount-budget",
        "schema": 1,
        "month": f"{analysis.period_start:%Y-%m}",
        "mode": analysis.mode,
        "status": analysis.status,
        "period_start": analysis.period_start.isoformat(),
        "period_end": analysis.period_end.isoformat(),
        "as_of": analysis.as_of.isoformat(),
        "currency": analysis.config.currency,
        "purpose_balances": [
            {"subject": subject, "currency": currency, "amount": _amount(amount)}
            for (subject, currency), amount in sorted(purpose_balances.items())
            if amount != 0
        ],
        "account_balances": [
            {
                "account": row.account,
                "subject": row.subject,
                "currency": row.currency,
                "amount": _amount(row.amount),
            }
            for row in analysis.balances
        ],
        "expenses": [
            {
                "subject": row.subject,
                "currency": row.currency,
                "amount": _amount(row.amount),
            }
            for row in analysis.expenses
        ],
        "limits": [
            {
                "subject": row.subject,
                "plan": _amount(row.plan),
                "carryover": _amount(row.carryover),
                "spent": _amount(row.spent),
                "theoretical": _amount(row.theoretical),
                "actual": _amount(row.actual),
                "max_spendable": _amount(row.max_spendable),
                "status": row.status,
            }
            for row in analysis.limits
        ],
        "allocations": [
            {
                "month": row.month,
                "subject": row.subject,
                "plan": _amount(row.plan),
                "actual": _amount(row.actual),
                "difference": _amount(row.difference),
                "balance": _amount(row.balance),
                "status": row.status,
            }
            for row in analysis.allocations
        ],
        "debts": [
            {
                "subject": row.subject,
                "currency": row.currency,
                "amount": _amount(row.amount),
            }
            for row in analysis.debts
        ],
        "flow_books": [
            {
                "account": row.account,
                "subject": row.subject,
                "currency": row.currency,
                "amount": _amount(row.amount),
            }
            for row in analysis.flow_books
        ],
        "securities": [
            {
                "account": row.account,
                "symbol": row.symbol,
                "fund": row.fund,
                "currency": row.currency,
                "quantity": _amount(row.quantity),
                "cost": _amount(row.cost),
                "cost_unit": _amount(row.cost_unit),
            }
            for row in analysis.securities
        ],
        "securities_realized": [
            {
                "account": row.account,
                "symbol": row.symbol,
                "fund": row.fund,
                "currency": row.currency,
                "amount": _amount(row.amount),
            }
            for row in analysis.securities_realized
        ],
        "income_default": _amount(analysis.income_default),
        "expense_default": _amount(analysis.expense_default),
        "debt_borrowed": _amount(analysis.debt_borrowed),
        "debt_repaid": _amount(analysis.debt_repaid),
        "issues": [
            {
                "code": issue.code,
                "file": issue.at.file if issue.at is not None else None,
                "line": issue.at.line if issue.at is not None else None,
                "problem": issue.problem,
                "fix": issue.fix,
            }
            for issue in analysis.issues
        ],
    }
