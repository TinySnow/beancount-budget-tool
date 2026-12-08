"""`query snapshot`：任意日期的预算科目分布。

必须按截止日之前的账本重算，不能用月末余额倒推，也不能用未来交易回填；
待审时只显示待审原因，不输出旧数字。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..audit import pending_text
from ..errors import InputError
from ..model import Analysis
from .common import compute_until, is_pending, parse_day


@dataclass(frozen=True)
class SnapshotRow:
    """某账户某用途在截止日的余额，附带是否可支付和账户类型。"""

    account: str
    subject: str
    currency: str
    amount: Decimal
    payable: bool
    kind: str


@dataclass(frozen=True)
class SnapshotSubjectRow:
    """按预算科目汇总后的余额。"""

    subject: str
    currency: str
    amount: Decimal
    payable: Decimal
    non_payable: Decimal


@dataclass(frozen=True)
class SnapshotResult:
    """一次快照查询的结果。"""

    as_of: date
    currency: str
    rows: tuple[SnapshotRow, ...]
    subjects: tuple[SnapshotSubjectRow, ...]


def _account_flags(analysis: Analysis, account: str) -> tuple[bool, str]:
    """返回账户是否可支付、账户类型；未声明账户按余额账户处理。"""

    rule = analysis.config.accounts.get(account)
    if rule is None:
        return True, "balance"
    return rule.payable, rule.kind


def query_snapshot(
    config_path: Path,
    date_text: str,
    *,
    account: str | None = None,
    currency: str | None = None,
) -> SnapshotResult | Analysis:
    """查询截止日的预算科目分布。

    返回值是 `Analysis` 时表示待审，调用方只展示待审原因，不展示数字。
    """

    as_of = parse_day(date_text, field="--date")
    analysis = compute_until(config_path, as_of, collect_all=True)
    if is_pending(analysis):
        return analysis

    rows: list[SnapshotRow] = []
    for row in analysis.balances:
        if account is not None and row.account != account:
            continue
        if currency is not None and row.currency != currency:
            continue
        payable, kind = _account_flags(analysis, row.account)
        rows.append(
            SnapshotRow(
                account=row.account,
                subject=row.subject,
                currency=row.currency,
                amount=row.amount,
                payable=payable,
                kind=kind,
            )
        )
    # 流水账户的累计申赎账面也要算进预算科目分布，否则用户会以为
    # 基金账户里的钱“消失了”。它不是现金，统一标成不可支付。
    for row in analysis.flow_books:
        if account is not None and row.account != account:
            continue
        if currency is not None and row.currency != currency:
            continue
        rows.append(
            SnapshotRow(
                account=row.account,
                subject=row.subject,
                currency=row.currency,
                amount=row.amount,
                payable=False,
                kind="flow",
            )
        )

    totals: dict[tuple[str, str], list[Decimal]] = {}
    for row in rows:
        values = totals.setdefault(
            (row.subject, row.currency), [Decimal("0"), Decimal("0")]
        )
        values[0] += row.amount
        if row.payable:
            values[1] += row.amount
    subjects = tuple(
        SnapshotSubjectRow(
            subject=subject,
            currency=item_currency,
            amount=amount,
            payable=payable,
            non_payable=amount - payable,
        )
        for (subject, item_currency), (amount, payable) in sorted(totals.items())
    )
    return SnapshotResult(
        as_of=analysis.as_of,
        currency=analysis.config.currency,
        rows=tuple(sorted(rows, key=lambda item: (item.account, item.subject, item.currency))),
        subjects=subjects,
    )


def _money(value: Decimal) -> str:
    return format(value, "f")


def _pad(text: str, width: int) -> str:
    """按中文宽度补空格；报告和查询的表格共用同一算法。"""

    from ..report import _pad as report_pad

    return report_pad(text, width)


def render_snapshot_text(result: SnapshotResult) -> str:
    """把快照结果渲染成文本。"""

    lines = [
        f"{result.as_of:%Y-%m-%d} 预算科目分布"
        f"（统计截止 {result.as_of:%Y-%m-%d}，报告币种 {result.currency}）",
        "",
        "【按预算科目汇总】",
    ]
    if result.subjects:
        subject_rows = [
            (
                row.subject,
                row.currency,
                _money(row.amount),
                _money(row.payable),
                _money(row.non_payable),
            )
            for row in result.subjects
        ]
        headers = ("科目", "币种", "合计", "可支付", "不可支付/证券")
        widths = [
            max(_pad_width(row[index]) for row in (headers, *subject_rows))
            for index in range(len(headers))
        ]
        for index, row in enumerate((headers, *subject_rows)):
            cells = [
                _pad(cell, widths[column]) for column, cell in enumerate(row)
            ]
            if index == 0:
                lines.append("  " + "  ".join(cells))
            else:
                lines.append("  " + "  ".join(cells))
    else:
        lines.append("  （无余额）")

    lines.extend(
        [
            "",
            "  注：`kind: flow` 的流水账户按累计申购/赎回账面列示，不是现金，"
            "不可用于支付。",
        ]
    )

    lines.extend(["", "【按账户明细】"])
    if result.rows:
        headers = ("账户", "预算科目", "币种", "余额", "账户类型", "可支付")
        rows = [
            (
                row.account,
                row.subject,
                row.currency,
                _money(row.amount),
                row.kind,
                "是" if row.payable else "否",
            )
            for row in result.rows
        ]
        widths = [
            max(_pad_width(row[index]) for row in (headers, *rows))
            for index in range(len(headers))
        ]
        for row in (headers, *rows):
            lines.append(
                "  " + "  ".join(
                    _pad(cell, widths[column]) for column, cell in enumerate(row)
                )
            )
    else:
        lines.append("  （无余额）")
    return "\n".join(lines) + "\n"


def _pad_width(text: str) -> int:
    from ..report import _width

    return _width(text)


def snapshot_to_dict(result: SnapshotResult) -> dict:
    """稳定的 JSON 结构；金额是十进制字符串。"""

    return {
        "as_of": result.as_of.isoformat(),
        "currency": result.currency,
        "subjects": [
            {
                "subject": row.subject,
                "currency": row.currency,
                "balance": _money(row.amount),
                "payable": _money(row.payable),
                "non_payable": _money(row.non_payable),
            }
            for row in result.subjects
        ],
        "accounts": [
            {
                "account": row.account,
                "subject": row.subject,
                "currency": row.currency,
                "balance": _money(row.amount),
                "payable": row.payable,
                "kind": row.kind,
            }
            for row in result.rows
        ],
    }


def run_snapshot_query(
    config_path: Path,
    date_text: str,
    *,
    account: str | None,
    currency: str | None,
    output_format: str,
) -> int:
    """CLI 入口：返回退出码。"""

    if output_format not in {"text", "json"}:
        raise InputError("`--format` 只能是 text 或 json")
    result = query_snapshot(
        config_path, date_text, account=account, currency=currency
    )
    if isinstance(result, Analysis):
        print(pending_text(result), end="")
        return 1
    if output_format == "json":
        print(json.dumps(snapshot_to_dict(result), ensure_ascii=False, indent=2))
    else:
        print(render_snapshot_text(result), end="")
    return 0
