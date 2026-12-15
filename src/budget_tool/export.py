"""把 `Analysis` 导出成文本、JSON 和 CSV。

导出只消费一次计算结果：

- `report_document` / `issues_document` 是 JSON 文档的唯一来源；
- `report_csv` / `issues_csv` 从同一份文档派生，保证 JSON 与 CSV 字段一致；
- 文本导出直接复用 `report.render`，和屏幕报告逐字一致。

所有金额都是精确十进制字符串（`format(value, "f")`），不经过二进制浮点，
不四舍五入，也不输出内部 ID、哈希或缓存路径。
"""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import report
from .warnings import build_advice
from .model import Analysis, Issue, Slice

_TOOL = "beancount-budget"
_SCHEMA = 1

#: 报告 CSV 的第一行固定表头；列顺序与 `_csv_row` 一一对应。
REPORT_CSV_HEADER = (
    "section,kind,name,account,currency,plan,spent,remaining,balance,"
    "carryover,overspend,cash_shortfall,net_allocation,difference,"
    "quantity,cost,cost_unit,amount,detail"
)
_REPORT_COLUMNS = tuple(REPORT_CSV_HEADER.split(","))

#: 待审清单 CSV 的第一行固定表头。
ISSUES_CSV_HEADER = "index,code,group,file,line,problem,evidence,fix,after,details"

#: 待审分组：key -> 中文标签。语义与 `audit.py` 的根因组一致，
#: 但这里刻意复制一份最小映射而不是 import audit（导出不依赖排版模块）。
_GROUP_LABEL: dict[str, str] = {
    "purpose": "缺用途标签/期初缺失",
    "slice": "切片与金额",
    "structure": "结构：交易级标签",
    "securities": "证券成本/价格/批次",
    "conversion": "本金保全转换",
    "debt": "负债",
    "other": "其他",
}
_GROUP_ORDER: tuple[str, ...] = tuple(_GROUP_LABEL)

#: 缺用途/期初类错误码：补标签或补声明后可以一次改好。
_PURPOSE_CODES = frozenset(
    {
        "FUND_SOURCE_AMBIGUOUS",
        "TRANSFER_INHERIT_AMBIGUOUS",
        "FLOW_BALANCE_PURPOSE_MISSING",
        "FLOW_PURPOSE_MISSING",
        "ACCOUNT_DECLARATION_MISSING",
        "OPENING_MISSING",
        "OPENING_MISMATCH",
        "OPENING_EXTRA",
    }
)

#: 切片金额不守恒类错误码；`SECURITIES_AMOUNT_MISMATCH` 根因是切片，
#: 必须优先于 `SECURITIES_*` 前缀规则。
_SLICE_CODES = frozenset(
    {
        "SECURITIES_AMOUNT_MISMATCH",
        "VOLUNTARY_NEGATIVE",
    }
)


class ExportError(Exception):
    """导出失败：目标已存在、目录不存在、写入失败等。"""


def _amount(value: Decimal | None) -> str | None:
    """把十进制金额转成精确字符串；None 保持 None。"""

    if value is None:
        return None
    return format(value, "f")


def analysis_to_dict(analysis: Analysis) -> dict:
    """里程碑 2 的稳定 JSON 形状；`compare.py` 依赖它，行为保持不变。"""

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


def _group_of(code: str) -> str:
    """把错误码归到稳定的根因组；语义与待审清单保持一致。"""

    normalized = str(code).strip().upper()
    if normalized in _PURPOSE_CODES:
        return "purpose"
    if normalized in _SLICE_CODES or normalized.startswith("SLICE_"):
        return "slice"
    if normalized == "TXN_TAG":
        return "structure"
    if normalized.startswith("SECURITIES_"):
        return "securities"
    if normalized.startswith("CONVERSION_"):
        return "conversion"
    if normalized.startswith("DEBT_"):
        return "debt"
    return "other"


def _period(analysis: Analysis) -> dict:
    return {
        "start": analysis.period_start.isoformat(),
        "end": analysis.period_end.isoformat(),
        "as_of": analysis.as_of.isoformat(),
    }


def _period_events(analysis: Analysis) -> list:
    """报告期内的事件；排序保证同一输入输出逐字节一致。"""

    events = [
        event
        for event in analysis.events
        if analysis.period_start <= event.date <= analysis.as_of
    ]
    events.sort(
        key=lambda event: (
            event.date,
            event.kind,
            event.subject,
            event.currency,
            event.amount,
            str(event.source) if event.source is not None else "",
        )
    )
    return events


def _event_total(events: list, kind: str, currency: str) -> Decimal:
    return sum(
        (
            event.amount
            for event in events
            if event.kind == kind and event.currency == currency
        ),
        Decimal("0"),
    )


def _ordered_issues(analysis: Analysis) -> list[Issue]:
    """按 (文件, 行号, 原始顺序) 排序，保证导出顺序稳定。"""

    indexed = list(enumerate(analysis.issues))
    indexed.sort(
        key=lambda pair: (
            pair[1].at.file if pair[1].at is not None else "",
            pair[1].at.line if pair[1].at is not None else 0,
            pair[0],
        )
    )
    return [issue for _, issue in indexed]


def _issue_fields(issue: Issue) -> dict:
    """待审条目的公共字段：定位、问题、证据、修复建议和预期结果。"""

    at = issue.at
    return {
        "file": at.file if at is not None else None,
        "line": at.line if at is not None else None,
        "problem": issue.problem,
        "evidence": issue.evidence,
        "fix": issue.fix,
        "after": issue.after,
        "details": list(issue.details),
    }


def _tracking_rows(analysis: Analysis) -> list[dict]:
    """专题净额，并尽量从事件里拆出支出/退款；拆不出时保持 null。"""

    buckets: dict[tuple[str, str], list[Decimal]] = {}
    for event in _period_events(analysis):
        if event.kind != "tracking":
            continue
        bucket = buckets.setdefault(
            (event.subject, event.currency), [Decimal("0"), Decimal("0")]
        )
        if event.amount > 0:
            bucket[0] += event.amount
        elif event.amount < 0:
            bucket[1] += -event.amount

    rows: list[dict] = []
    for row in sorted(analysis.tracking, key=lambda item: (item.currency, item.name)):
        bucket = buckets.get((row.name, row.currency))
        if bucket is not None and bucket[0] - bucket[1] == row.amount:
            expense = _amount(bucket[0])
            refund = _amount(bucket[1])
        else:
            # 没有对应事件明细时只给净额，不编造支出/退款。
            expense = None
            refund = None
        rows.append(
            {
                "name": row.name,
                "expense": expense,
                "refund": refund,
                "net": _amount(row.amount),
                "currency": row.currency,
            }
        )
    return rows


def _slice_rows(slices: tuple[Slice, ...]) -> list[dict]:
    """把用途切片导出成名称 + 精确金额，按名称排序。"""

    return [
        {"name": item.name, "amount": _amount(item.amount)}
        for item in sorted(slices, key=lambda item: (item.name, item.amount))
    ]


def report_document(analysis: Analysis) -> dict:
    """完整报告 JSON 文档；JSON 和 CSV 都从这份文档派生。"""

    config = analysis.config
    currency = config.currency
    events = _period_events(analysis)
    cap = analysis.cap
    totals = report.overview_totals(analysis)
    purposes: dict[str, Decimal] = defaultdict(Decimal)
    for row in analysis.balances:
        if row.currency == currency:
            purposes[row.subject] += row.amount

    return {
        "tool": _TOOL,
        "schema": _SCHEMA,
        "mode": analysis.mode,
        "period": _period(analysis),
        "currency": currency,
        "status": analysis.status,
        "totals": {
            "currency": currency,
            # 与文本报告「总览」逐字一致；手机端不再自己汇总。
            "purpose_balance": _amount(totals.purpose),
            "unbudgeted_balance": _amount(totals.unbudgeted),
            "debt_balance": _amount(totals.debt),
            "securities_cost": _amount(totals.securities_cost),
            "flow_book": _amount(totals.flow_book),
            "warning_count": totals.warning_count,
            "purposes": [
                {
                    "subject": subject,
                    "currency": currency,
                    "balance": _amount(amount),
                }
                for subject, amount in sorted(purposes.items())
                if amount != 0
            ],
        },
        "cycle": {
            "mode": config.cycle_mode,
            "cap_start": cap.start.isoformat() if cap is not None else None,
            "cap_end": (
                cap.end.isoformat() if cap is not None and cap.end is not None else None
            ),
        },
        "overview": {
            "income": _amount(_event_total(events, "income", currency)),
            "expense": _amount(_event_total(events, "expense", currency)),
            "debt_borrowed": _amount(analysis.debt_borrowed),
            "debt_repaid": _amount(analysis.debt_repaid),
            # Analysis 目前没有跨账户转移的汇总字段；不凭空计算，给 null。
            "transfer_in": None,
            "transfer_out": None,
            "income_default": _amount(analysis.income_default),
            "expense_default": _amount(analysis.expense_default),
        },
        "limits": [
            {
                "name": row.subject,
                "kind": "limit",
                "plan": _amount(row.plan),
                "carryover": _amount(row.carryover),
                "spent": _amount(row.spent),
                "theoretical_remaining": _amount(row.theoretical),
                "actual_remaining": _amount(row.actual),
                "max_spendable": _amount(row.max_spendable),
                "overspend": _amount(row.overspend),
                "cash_shortfall": _amount(row.cash_shortfall),
                "status": row.status,
                "currency": row.currency,
            }
            for row in sorted(
                analysis.limits, key=lambda item: (item.currency, item.subject)
            )
        ],
        "allocations": [
            {
                "name": row.subject,
                "kind": "growth",
                "month": row.month,
                "plan": _amount(row.plan),
                "net_allocation": _amount(row.actual),
                "difference": _amount(row.difference),
                "balance": _amount(row.balance),
                "status": row.status,
                "currency": row.currency,
            }
            for row in sorted(
                analysis.allocations,
                key=lambda item: (item.month, item.currency, item.subject),
            )
        ],
        "range_movements": [
            {
                "subject": row.subject,
                "currency": row.currency,
                "opening": _amount(row.opening),
                "net_allocation": _amount(row.net_allocation),
                "closing": _amount(row.closing),
            }
            for row in sorted(
                analysis.range_movements,
                key=lambda item: (item.currency, item.subject),
            )
        ],
        "balances": [
            {
                "account": row.account,
                "subject": row.subject,
                "balance": _amount(row.amount),
                "currency": row.currency,
            }
            for row in sorted(
                analysis.balances,
                key=lambda item: (item.currency, item.account, item.subject),
            )
        ],
        "tracking": _tracking_rows(analysis),
        "debts": [
            {
                "subject": row.subject,
                "balance": _amount(row.amount),
                "currency": row.currency,
            }
            for row in sorted(
                analysis.debts, key=lambda item: (item.currency, item.subject)
            )
        ],
        "unbudgeted": [
            {
                "account": row.account,
                "amount": _amount(row.amount),
                "currency": row.currency,
            }
            for row in sorted(
                analysis.unbudgeted, key=lambda item: (item.currency, item.account)
            )
        ],
        "events": [
            {
                "date": event.date.isoformat(),
                "kind": event.kind,
                "subject": event.subject,
                "amount": _amount(event.amount),
                "currency": event.currency,
                "source": str(event.source) if event.source is not None else None,
            }
            for event in events
        ],
        "transfer_mismatches": [
            {
                "date": row.date.isoformat(),
                "from_account": row.from_account,
                "to_account": row.to_account,
                "currency": row.currency,
                "amount": _amount(row.amount),
                "from_slices": _slice_rows(row.from_slices),
                "to_slices": _slice_rows(row.to_slices),
                "source": str(row.source) if row.source is not None else None,
            }
            for row in sorted(
                analysis.transfer_mismatches,
                key=lambda item: (
                    item.date,
                    item.from_account,
                    item.to_account,
                    item.currency,
                ),
            )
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
            for row in sorted(
                analysis.securities,
                key=lambda item: (
                    item.account,
                    item.symbol,
                    item.fund,
                    item.currency,
                ),
            )
        ],
        "securities_lots": [
            {
                "date": event.date.isoformat(),
                "kind": event.kind,
                "account": event.account,
                "symbol": event.symbol,
                "fund": event.fund,
                "currency": event.currency,
                "quantity": _amount(event.quantity),
                "cost_unit": _amount(event.cost_unit),
                "cost_total": _amount(event.cost_total),
                "lot_date": event.lot_date.isoformat(),
                "price_unit": _amount(event.price_unit),
                "proceeds": _amount(event.proceeds),
                "fee": _amount(event.fee),
                "realized": _amount(event.realized),
                "source": str(event.source) if event.source is not None else None,
                "description": event.description,
            }
            for event in sorted(
                analysis.securities_lots,
                key=lambda item: (
                    item.date,
                    item.account,
                    item.symbol,
                    item.lot_date,
                    item.cost_unit,
                ),
            )
        ],
        "securities_realized": [
            {
                "account": row.account,
                "symbol": row.symbol,
                "fund": row.fund,
                "currency": row.currency,
                "amount": _amount(row.amount),
            }
            for row in sorted(
                analysis.securities_realized,
                key=lambda item: (
                    item.account,
                    item.symbol,
                    item.fund,
                    item.currency,
                ),
            )
        ],
        "flow_books": [
            {
                "account": row.account,
                "subject": row.subject,
                "currency": row.currency,
                "amount": _amount(row.amount),
            }
            for row in sorted(
                analysis.flow_books,
                key=lambda item: (item.account, item.subject, item.currency),
            )
        ],
        "defaults": {
            "income_purpose": config.income_purpose,
            "expense_purpose": config.expense_purpose,
            "expense_category": config.expense_category,
            "income_category": config.income_category,
        },
        "warnings": [
            {"kind": item.kind, "title": item.title, "lines": list(item.lines)}
            for item in build_advice(analysis)
        ],
        "issues": [
            {"code": issue.code, **_issue_fields(issue)}
            for issue in _ordered_issues(analysis)
        ],
    }


def issues_document(analysis: Analysis) -> dict:
    """待审清单 JSON 文档：总数、分组和每条可执行的修复建议。"""

    ordered = _ordered_issues(analysis)
    entries: list[dict] = []
    for index, issue in enumerate(ordered, start=1):
        entries.append(
            {
                "index": index,
                "code": issue.code,
                "group": _group_of(issue.code),
                **_issue_fields(issue),
            }
        )
    counts = Counter(entry["group"] for entry in entries)
    groups = [
        {"key": key, "label": _GROUP_LABEL[key], "count": counts[key]}
        for key in _GROUP_ORDER
        if counts[key]
    ]
    return {
        "tool": _TOOL,
        "schema": _SCHEMA,
        "mode": analysis.mode,
        "period": _period(analysis),
        "currency": analysis.config.currency,
        "status": "pending",
        "total": len(entries),
        "groups": groups,
        "issues": entries,
    }


def _csv_cell(value: Any) -> str:
    """CSV 单元格：None 写空串，金额用完整精度，绝不带千分位。"""

    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _csv_row(**values: Any) -> list[str]:
    """按固定表头顺序排好一行的单元格。"""

    return [_csv_cell(values.get(column)) for column in _REPORT_COLUMNS]


def _detail(pairs: list[tuple[str, Any]]) -> str:
    """把没有独立列的稳定字段拼成 key=value;...。"""

    parts: list[str] = []
    for key, value in pairs:
        if value is None or value == "":
            continue
        parts.append(f"{key}={_csv_cell(value)}")
    return ";".join(parts)


def _one_line(value: Any) -> str:
    """CSV 的文本字段保持单行，避免一条记录跨多行。"""

    if value is None:
        return ""
    text = str(value)
    return text.replace("\r\n", "；").replace("\n", "；").replace("\r", "；")


def _csv_text(header: str, rows: list[list[str]]) -> str:
    """用标准库 csv 生成 UTF-8 中文原样、LF 换行的文本。"""

    buffer = io.StringIO()
    writer = csv.writer(
        buffer, lineterminator="\n", quoting=csv.QUOTE_MINIMAL
    )
    writer.writerow(header.split(","))
    writer.writerows(rows)
    return buffer.getvalue()


def _report_rows(document: dict) -> list[list[str]]:
    """把报告文档摊平成一行一个数据点的长表。"""

    rows: list[list[str]] = []
    currency = document["currency"]

    for key in (
        "income",
        "expense",
        "debt_borrowed",
        "debt_repaid",
        "transfer_in",
        "transfer_out",
        "income_default",
        "expense_default",
    ):
        value = document["overview"][key]
        if value is None:
            continue
        rows.append(
            _csv_row(
                section="overview",
                kind="overview",
                name=key,
                currency=currency,
                amount=value,
            )
        )

    for row in document["limits"]:
        rows.append(
            _csv_row(
                section="limits",
                kind=row["kind"],
                name=row["name"],
                currency=row["currency"],
                plan=row["plan"],
                spent=row["spent"],
                remaining=row["actual_remaining"],
                carryover=row["carryover"],
                overspend=row["overspend"],
                cash_shortfall=row["cash_shortfall"],
                detail=_detail(
                    [
                        ("status", row["status"]),
                        ("theoretical_remaining", row["theoretical_remaining"]),
                        ("max_spendable", row["max_spendable"]),
                    ]
                ),
            )
        )

    for row in document["allocations"]:
        rows.append(
            _csv_row(
                section="allocations",
                kind=row["kind"],
                name=row["name"],
                currency=row["currency"],
                plan=row["plan"],
                net_allocation=row["net_allocation"],
                difference=row["difference"],
                balance=row["balance"],
                detail=_detail(
                    [("month", row["month"]), ("status", row["status"])]
                ),
            )
        )

    for row in document["range_movements"]:
        rows.append(
            _csv_row(
                section="range_movements",
                kind="range",
                name=row["subject"],
                currency=row["currency"],
                net_allocation=row["net_allocation"],
                balance=row["closing"],
                amount=row["opening"],
            )
        )

    for row in document["balances"]:
        rows.append(
            _csv_row(
                section="balances",
                kind="balance",
                name=row["subject"],
                account=row["account"],
                currency=row["currency"],
                balance=row["balance"],
            )
        )

    for row in document["warnings"]:
        rows.append(
            _csv_row(
                section="warnings",
                kind=row["kind"],
                name=row["title"],
                detail=" | ".join(row["lines"]),
            )
        )

    for row in document["tracking"]:
        rows.append(
            _csv_row(
                section="tracking",
                kind="tracking",
                name=row["name"],
                currency=row["currency"],
                amount=row["net"],
                detail=_detail(
                    [("expense", row["expense"]), ("refund", row["refund"])]
                ),
            )
        )

    for row in document["debts"]:
        rows.append(
            _csv_row(
                section="debts",
                kind="debt",
                name=row["subject"],
                currency=row["currency"],
                balance=row["balance"],
            )
        )

    for row in document["unbudgeted"]:
        rows.append(
            _csv_row(
                section="unbudgeted",
                kind="unbudgeted",
                account=row["account"],
                currency=row["currency"],
                amount=row["amount"],
            )
        )

    for row in document["events"]:
        rows.append(
            _csv_row(
                section="events",
                kind=row["kind"],
                name=row["subject"],
                currency=row["currency"],
                amount=row["amount"],
                detail=_detail(
                    [("date", row["date"]), ("source", row["source"])]
                ),
            )
        )

    for row in document["transfer_mismatches"]:
        rows.append(
            _csv_row(
                section="transfer_mismatches",
                kind="transfer",
                account=f"{row['from_account']}->{row['to_account']}",
                currency=row["currency"],
                amount=row["amount"],
                detail=_detail(
                    [
                        ("date", row["date"]),
                        (
                            "from_slices",
                            "、".join(
                                f"{item['name']} {item['amount']}"
                                for item in row["from_slices"]
                            ),
                        ),
                        (
                            "to_slices",
                            "、".join(
                                f"{item['name']} {item['amount']}"
                                for item in row["to_slices"]
                            ),
                        ),
                        ("source", row["source"]),
                    ]
                ),
            )
        )

    for row in document["securities"]:
        rows.append(
            _csv_row(
                section="securities",
                kind="holding",
                name=row["symbol"],
                account=row["account"],
                currency=row["currency"],
                quantity=row["quantity"],
                cost=row["cost"],
                cost_unit=row["cost_unit"],
                detail=_detail([("fund", row["fund"])]),
            )
        )

    for row in document["securities_lots"]:
        rows.append(
            _csv_row(
                section="securities_lots",
                kind=row["kind"],
                name=row["symbol"],
                account=row["account"],
                currency=row["currency"],
                quantity=row["quantity"],
                cost=row["cost_total"],
                cost_unit=row["cost_unit"],
                amount=row["proceeds"],
                detail=_detail(
                    [
                        ("fund", row["fund"]),
                        ("lot_date", row["lot_date"]),
                        ("date", row["date"]),
                        ("fee", row["fee"]),
                        ("realized", row["realized"]),
                        ("source", row["source"]),
                    ]
                ),
            )
        )

    for row in document["securities_realized"]:
        rows.append(
            _csv_row(
                section="securities_realized",
                kind="realized",
                name=row["symbol"],
                account=row["account"],
                currency=row["currency"],
                amount=row["amount"],
                detail=_detail([("fund", row["fund"])]),
            )
        )

    for row in document["flow_books"]:
        rows.append(
            _csv_row(
                section="flow_books",
                kind="flow_book",
                name=row["subject"],
                account=row["account"],
                currency=row["currency"],
                amount=row["amount"],
            )
        )

    return rows


def report_csv(analysis: Analysis) -> str:
    """完整报告 CSV；和 `report_document` 使用同一份字段值。"""

    return _csv_text(REPORT_CSV_HEADER, _report_rows(report_document(analysis)))


def issues_csv(analysis: Analysis) -> str:
    """待审清单 CSV；和 `issues_document` 使用同一份字段值。"""

    document = issues_document(analysis)
    rows = [
        [
            entry["index"],
            entry["code"],
            entry["group"],
            entry["file"],
            entry["line"],
            _one_line(entry["problem"]),
            _one_line(entry["evidence"]),
            _one_line(entry["fix"]),
            _one_line(entry["after"]),
            "；".join(_one_line(item) for item in entry["details"]),
        ]
        for entry in document["issues"]
    ]
    return _csv_text(ISSUES_CSV_HEADER, rows)


def text_export(analysis: Analysis, *, pending: bool = False) -> str:
    """文本导出：复用报告渲染；`pending=True` 时只要待审清单。"""

    if pending and analysis.status != "pending":
        return f"{analysis.period_start:%Y-%m-%d} 已认证，没有待审项。\n"
    return report.render(analysis)


def write_export(text: str, path: Path) -> None:
    """原子写出 UTF-8 文件：不覆盖已有文件，失败不留半截文件。"""

    target = Path(path)
    if target.exists():
        raise ExportError(f"目标文件已存在：{target}")
    parent = target.parent
    if not parent.is_dir():
        raise ExportError(f"目标目录不存在：{parent}")

    payload = text if text.endswith("\n") else text + "\n"
    temp_path: Path | None = None
    try:
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=parent
        )
        temp_path = Path(temp_name)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, target)
        temp_path = None
    except OSError as exc:
        raise ExportError(f"写入导出文件失败：{target}（{exc}）") from exc
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass


def export_text(
    analysis: Analysis,
    kind: str,
    fmt: str,
    *,
    pending: bool = False,
    path: Path | None = None,
) -> str:
    """统一导出入口：kind=report/issues，fmt=text/json/csv，可选原子写文件。"""

    if kind not in {"report", "issues"}:
        raise ExportError(f"不支持的导出类型：{kind}（只能是 report 或 issues）")
    if fmt not in {"text", "json", "csv"}:
        raise ExportError(f"不支持的导出格式：{fmt}（只能是 text、json 或 csv）")

    if kind == "issues":
        if fmt == "text":
            text = text_export(analysis, pending=True)
        elif fmt == "json":
            text = json.dumps(
                issues_document(analysis), ensure_ascii=False, indent=2
            ) + "\n"
        else:
            text = issues_csv(analysis)
    else:
        if fmt == "text":
            text = text_export(analysis, pending=pending)
        elif fmt == "json":
            text = json.dumps(
                report_document(analysis), ensure_ascii=False, indent=2
            ) + "\n"
        else:
            text = report_csv(analysis)

    if path is not None:
        write_export(text, Path(path))
    return text
