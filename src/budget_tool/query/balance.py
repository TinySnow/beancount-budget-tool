"""`query balance`：某个预算科目跨周期的累计余额和本期变动。

复用 `query flow` 的同一套计算（`query_flow`），不另写余额公式。默认从
起算日开始累计，因此能回答「这笔钱现在还剩多少」这类长周期问题。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..audit import pending_text
from ..config import load_config
from ..errors import InputError
from ..model import Analysis
from .common import parse_range_end, parse_range_start
from .flow import QueryFlowResult, query_flow


@dataclass(frozen=True)
class BalanceMonthRow:
    """某个自然月的净变动和月末累计余额。"""

    month: str
    currency: str
    change: Decimal
    closing: Decimal


@dataclass(frozen=True)
class BalanceAccountRow:
    """期末时某账户承担的该预算科目余额。

    `kind` 为 `flow_book` 时表示流水账户的累计申赎账面，不是现金。
    """

    account: str
    currency: str
    amount: Decimal
    kind: str = "balance"


@dataclass(frozen=True)
class BalanceTotalRow:
    """按币种汇总的期初、本期变动和期末。"""

    currency: str
    opening: Decimal
    change: Decimal
    closing: Decimal


@dataclass(frozen=True)
class BalanceResult:
    """一个预算科目的累计余额查询结果。"""

    subject: str
    start: date
    end: date
    totals: tuple[BalanceTotalRow, ...]
    months: tuple[BalanceMonthRow, ...]
    accounts: tuple[BalanceAccountRow, ...]
    includes_flow_books: bool = False


def query_balance(
    config_path: Path,
    subject: str,
    *,
    from_text: str | None = None,
    to_text: str | None = None,
) -> BalanceResult | Analysis:
    """查询预算科目跨期累计余额；待审时返回 `Analysis`。"""

    if not subject.strip():
        raise InputError("`--subject` 不能为空")
    config = load_config(config_path)
    start = (
        parse_range_start(from_text)
        if from_text is not None
        else config.cutover
    )
    end = parse_range_end(to_text) if to_text is not None else date.today()
    if start > end:
        raise InputError("`--from` 不能晚于 `--to`")

    result = query_flow(
        config_path,
        start.isoformat(),
        end.isoformat(),
        subject=subject,
        order="asc",
        as_of_date=end.isoformat(),
    )
    if not isinstance(result, QueryFlowResult):
        raise InputError("查询计算返回了意外结果")
    analysis = result.analysis
    if analysis is None or analysis.status != "certified":
        if analysis is not None:
            return analysis
        raise InputError("查询计算没有返回状态")

    opening: dict[str, Decimal] = {}
    for row in result.opening:
        opening[row.currency] = opening.get(row.currency, Decimal("0")) + row.balance
    change: dict[str, Decimal] = {}
    month_change: dict[tuple[str, str], Decimal] = {}
    for row in result.changes:
        change[row.currency] = change.get(row.currency, Decimal("0")) + row.amount
        key = (f"{row.date:%Y-%m}", row.currency)
        month_change[key] = month_change.get(key, Decimal("0")) + row.amount
    closing: dict[str, Decimal] = {}
    for row in result.closing:
        closing[row.currency] = closing.get(row.currency, Decimal("0")) + row.balance

    totals = tuple(
        BalanceTotalRow(
            currency=currency,
            opening=opening.get(currency, Decimal("0")),
            change=change.get(currency, Decimal("0")),
            closing=closing.get(currency, Decimal("0")),
        )
        for currency in sorted(set(opening) | set(change) | set(closing))
    )

    months: list[BalanceMonthRow] = []
    for currency in sorted({key[1] for key in month_change} | set(opening)):
        running = opening.get(currency, Decimal("0"))
        for month, item_currency in sorted(month_change):
            if item_currency != currency:
                continue
            running += month_change[(month, currency)]
            months.append(
                BalanceMonthRow(
                    month=month,
                    currency=currency,
                    change=month_change[(month, currency)],
                    closing=running,
                )
            )

    accounts = tuple(
        BalanceAccountRow(
            account=row.account,
            currency=row.currency,
            amount=row.balance,
            kind=row.kind,
        )
        for row in result.closing
        if row.balance != 0
    )
    includes_flow_books = any(
        row.kind == "flow_book"
        for row in (*result.opening, *result.changes, *result.closing)
    )
    return BalanceResult(
        subject=subject,
        start=start,
        end=end,
        totals=totals,
        months=tuple(months),
        accounts=accounts,
        includes_flow_books=includes_flow_books,
    )


def _money(value: Decimal) -> str:
    return format(value, "f")


def render_balance_text(result: BalanceResult) -> str:
    """把累计余额查询渲染成文本。"""

    lines = [
        f"预算科目「{result.subject}」累计余额"
        f"（{result.start:%Y-%m-%d} ~ {result.end:%Y-%m-%d}）",
        "",
        "【按币种汇总】",
        "  币种  期初累计  本期变动  期末余额",
    ]
    if result.totals:
        for row in result.totals:
            lines.append(
                f"  {row.currency}  {_money(row.opening)}  "
                f"{_money(row.change)}  {_money(row.closing)}"
            )
    else:
        lines.append("  （无余额）")

    lines.extend(["", "【按自然月】"])
    if result.months:
        lines.append("  月份     币种  本期变动  期末余额")
        for row in result.months:
            lines.append(
                f"  {row.month}  {row.currency}  "
                f"{_money(row.change)}  {_money(row.closing)}"
            )
    else:
        lines.append("  （区间内没有变动）")

    if result.includes_flow_books:
        lines.extend(
            [
                "",
                "注：本结果含流水账户的累计申购/赎回账面（不可支付），",
                "    与报告【用途汇总】的“其他”一致。",
            ]
        )

    lines.extend(["", "【按账户分布（期末）】"])
    if result.accounts:
        lines.append("  账户  币种  余额")
        for row in result.accounts:
            suffix = "（流水账面）" if row.kind == "flow_book" else ""
            lines.append(
                f"  {row.account}{suffix}  {row.currency}  {_money(row.amount)}"
            )
    else:
        lines.append("  （无）")
    return "\n".join(lines) + "\n"


def balance_to_dict(result: BalanceResult) -> dict:
    """稳定的 JSON 结构；金额是十进制字符串。"""

    return {
        "subject": result.subject,
        "start": result.start.isoformat(),
        "end": result.end.isoformat(),
        "totals": [
            {
                "currency": row.currency,
                "opening": _money(row.opening),
                "change": _money(row.change),
                "closing": _money(row.closing),
            }
            for row in result.totals
        ],
        "months": [
            {
                "month": row.month,
                "currency": row.currency,
                "change": _money(row.change),
                "closing": _money(row.closing),
            }
            for row in result.months
        ],
        "accounts": [
            {
                "account": row.account,
                "currency": row.currency,
                "balance": _money(row.amount),
                "kind": row.kind,
            }
            for row in result.accounts
        ],
        "includes_flow_books": result.includes_flow_books,
    }


def run_balance_query(
    config_path: Path,
    subject: str,
    *,
    from_text: str | None,
    to_text: str | None,
    output_format: str,
) -> int:
    """CLI 入口：返回退出码。"""

    if output_format not in {"text", "json"}:
        raise InputError("`--format` 只能是 text 或 json")
    result = query_balance(
        config_path, subject, from_text=from_text, to_text=to_text
    )
    if isinstance(result, Analysis):
        print(pending_text(result), end="")
        return 1
    if output_format == "json":
        print(json.dumps(balance_to_dict(result), ensure_ascii=False, indent=2))
    else:
        print(render_balance_text(result), end="")
    return 0
