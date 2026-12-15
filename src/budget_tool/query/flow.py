"""查询命令：按预算科目和账户查看流水。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..audit import pending_text
from ..engine import compute
from ..errors import InputError
from ..model import Analysis, FlowBookEvent, Source
from ..state import BalanceTrace


@dataclass(frozen=True)
class QueryFlowRow:
    """一笔余额变动或流水账户账面变动。

    `kind` 为 `balance` 时 `balance` 是现金余额；为 `flow_book` 时是
    该流水账户的累计申购/赎回账面，允许为负，不是现金。
    """

    date: date
    account: str
    subject: str
    currency: str
    amount: Decimal
    balance: Decimal
    description: str
    source: str
    kind: str = "balance"


@dataclass(frozen=True)
class QueryFlowResult:
    from_month: str
    to_month: str
    start: date
    end: date
    subject: str | None
    account: str | None
    currency: str | None
    order: str
    opening: tuple[QueryFlowRow, ...]
    changes: tuple[QueryFlowRow, ...]
    closing: tuple[QueryFlowRow, ...]
    ledger_source: Source | None
    analysis: Analysis | None = None


def _start_date(value: str) -> date:
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        year, number = (int(part) for part in value.split("-", 1))
        return date(year, number, 1)
    except (ValueError, TypeError) as exc:
        raise InputError("`--from/--to` 必须是 YYYY-MM 或 YYYY-MM-DD") from exc


def _end_date(value: str) -> date:
    from calendar import monthrange

    if len(value) == 10:
        return date.fromisoformat(value)
    start = _start_date(value)
    return date(start.year, start.month, monthrange(start.year, start.month)[1])


def _matches(
    account: str,
    subject: str,
    currency: str,
    wanted_account: str | None,
    wanted_subject: str | None,
    wanted_currency: str | None,
) -> bool:
    return (
        (wanted_account is None or account == wanted_account)
        and (wanted_subject is None or subject == wanted_subject)
        and (wanted_currency is None or currency == wanted_currency)
    )


def query_flow(
    config_path: Path,
    from_month: str,
    to_month: str,
    *,
    subject: str | None = None,
    account: str | None = None,
    currency: str | None = None,
    order: str = "desc",
    as_of_date: str | None = None,
) -> QueryFlowResult | object:
    """查询某个用途/账户在区间内的逐笔余额变化。

    返回 `Analysis` 表示待审，调用方只展示待审原因，不展示数字。
    `as_of_date` 用于把统计截止日提前到区间终点，避免区间之后的交易
    影响待审判断；默认按目标月份的月末。
    """

    start = _start_date(from_month)
    end = _end_date(to_month)
    target_month = to_month[:7] if len(to_month) == 10 else to_month
    if start > end:
        raise InputError("`--from` 不能晚于 `--to`")
    if order not in {"asc", "desc"}:
        raise InputError("`--order` 只能是 asc 或 desc")
    trace: list[BalanceTrace] = []
    flow_trace: list[FlowBookEvent] = []
    analysis = compute(
        config_path,
        target_month,
        as_of_date=as_of_date,
        trace=trace,
        flow_trace=flow_trace,
        collect_all=True,
    )
    query_end = min(end, analysis.as_of)
    if query_end < start:
        raise InputError("查询区间还没有账本数据")

    account_rule = analysis.config.accounts.get(account) if account else None
    if account is not None and account_rule is not None and account_rule.kind == "flow":
        return _query_flow_book(
            analysis,
            flow_trace,
            start,
            query_end,
            from_month,
            to_month,
            subject,
            account,
            currency,
            order,
        )

    # 余额账户：现金腿的逐笔变动。
    opening: dict[tuple[str, str, str], Decimal] = {}

    def add_opening(key: tuple[str, str, str], amount: Decimal) -> None:
        opening[key] = opening.get(key, Decimal("0")) + amount

    # config.opening 的键是 (account, currency, subject)。
    for (acct, cur, subj), amount in analysis.config.opening.items():
        if _matches(acct, subj, cur, account, subject, currency):
            add_opening((acct, subj, cur), amount)
    for item in trace:
        if item.date >= start:
            break
        if _matches(
            item.account, item.subject, item.currency, account, subject, currency
        ):
            add_opening(
                (item.account, item.subject, item.currency), item.amount
            )

    # 流水账户：累计申购/赎回的账面，和现金余额并列展示。
    # 基金买入时，现金腿会出现在余额账户；如果只查用途，买入目标（基金账户）
    # 原本会“断”在扣钱这一步，所以这里把 flow 事件也当作流水的一侧列出。
    flow_opening: dict[tuple[str, str, str], Decimal] = {}
    for event in flow_trace:
        if event.date >= start:
            continue
        if not _matches(
            event.account, event.subject, event.currency, account, subject, currency
        ):
            continue
        key = (event.account, event.subject, event.currency)
        signed = event.amount if event.kind == "purchase" else -event.amount
        flow_opening[key] = flow_opening.get(key, Decimal("0")) + signed

    opening_rows = tuple(
        QueryFlowRow(
            date=start,
            account=acct,
            subject=subj,
            currency=cur,
            amount=Decimal("0"),
            balance=amount,
            description="期初（流水账面）" if kind == "flow_book" else "期初",
            source="—",
            kind=kind,
        )
        for (acct, subj, cur), amount, kind in _merged_opening(
            opening, flow_opening
        )
    )
    balances: dict[tuple[str, str, str], Decimal] = dict(opening)
    changes: list[QueryFlowRow] = []
    for item in trace:
        if item.date < start or item.date > query_end:
            continue
        if not _matches(
            item.account, item.subject, item.currency, account, subject, currency
        ):
            continue
        key = (item.account, item.subject, item.currency)
        balances[key] = balances.get(key, Decimal("0")) + item.amount
        changes.append(
            QueryFlowRow(
                date=item.date,
                account=item.account,
                subject=item.subject,
                currency=item.currency,
                amount=item.amount,
                balance=balances[key],
                description=item.description,
                source=str(item.source) if item.source is not None else "—",
            )
        )

    flow_balances: dict[tuple[str, str, str], Decimal] = dict(flow_opening)
    flow_changes: list[QueryFlowRow] = []
    for event in flow_trace:
        if event.date < start or event.date > query_end:
            continue
        if not _matches(
            event.account, event.subject, event.currency, account, subject, currency
        ):
            continue
        key = (event.account, event.subject, event.currency)
        signed = event.amount if event.kind == "purchase" else -event.amount
        flow_balances[key] = flow_balances.get(key, Decimal("0")) + signed
        label = "申购" if event.kind == "purchase" else "赎回"
        description = f"{label} {event.description}".strip()
        flow_changes.append(
            QueryFlowRow(
                date=event.date,
                account=event.account,
                subject=event.subject,
                currency=event.currency,
                amount=signed,
                balance=flow_balances[key],
                description=description,
                source=str(event.source) if event.source is not None else "—",
                kind="flow_book",
            )
        )

    # 同一天里现金腿在前、流水账面在后；跨日期按日期排序。
    combined = changes + flow_changes
    combined.sort(key=lambda row: row.date)
    if order == "desc":
        combined.reverse()
    closing_rows: list[QueryFlowRow] = []
    for (acct, subj, cur), amount in sorted(balances.items()):
        closing_rows.append(
            QueryFlowRow(
                date=query_end,
                account=acct,
                subject=subj,
                currency=cur,
                amount=Decimal("0"),
                balance=amount,
                description="期末",
                source="—",
            )
        )
    for (acct, subj, cur), amount in sorted(flow_balances.items()):
        if amount == 0:
            continue
        closing_rows.append(
            QueryFlowRow(
                date=query_end,
                account=acct,
                subject=subj,
                currency=cur,
                amount=Decimal("0"),
                balance=amount,
                description="期末（流水账面）",
                source="—",
                kind="flow_book",
            )
        )
    return QueryFlowResult(
        from_month=from_month,
        to_month=to_month,
        start=start,
        end=query_end,
        subject=subject,
        account=account,
        currency=currency,
        order=order,
        opening=opening_rows,
        changes=tuple(combined),
        closing=tuple(closing_rows),
        ledger_source=None,
        analysis=analysis,
    )


def _merged_opening(
    opening: dict[tuple[str, str, str], Decimal],
    flow_opening: dict[tuple[str, str, str], Decimal],
) -> list[tuple[tuple[str, str, str], Decimal, str]]:
    """合并余额账户期初和流水账户期初账面，过滤零值并按账户排序。"""

    rows: list[tuple[tuple[str, str, str], Decimal, str]] = []
    for key, amount in opening.items():
        if amount != 0:
            rows.append((key, amount, "balance"))
    for key, amount in flow_opening.items():
        if amount != 0:
            rows.append((key, amount, "flow_book"))
    rows.sort(key=lambda item: (item[0], item[2]))
    return rows


def _query_flow_book(
    analysis,
    flow_trace: list[FlowBookEvent],
    start: date,
    end: date,
    from_month: str,
    to_month: str,
    subject: str | None,
    account: str | None,
    currency: str | None,
    order: str,
) -> QueryFlowResult:
    """flow 账户查累计申赎流水，而不是 balance 余额。"""

    opening: dict[tuple[str, str, str], Decimal] = {}
    changes: list[QueryFlowRow] = []
    for event in flow_trace:
        if not _matches(
            event.account, event.subject, event.currency, account, subject, currency
        ):
            continue
        signed = event.amount if event.kind == "purchase" else -event.amount
        key = (event.account, event.subject, event.currency)
        if event.date < start:
            opening[key] = opening.get(key, Decimal("0")) + signed
            continue
        if event.date > end:
            continue
        opening.setdefault(key, Decimal("0"))
    balances = dict(opening)
    for event in flow_trace:
        if event.date < start or event.date > end:
            continue
        if not _matches(
            event.account, event.subject, event.currency, account, subject, currency
        ):
            continue
        signed = event.amount if event.kind == "purchase" else -event.amount
        key = (event.account, event.subject, event.currency)
        balances[key] = balances.get(key, Decimal("0")) + signed
        changes.append(
            QueryFlowRow(
                date=event.date,
                account=event.account,
                subject=event.subject,
                currency=event.currency,
                amount=signed,
                balance=balances[key],
                description=event.description,
                source=str(event.source) if event.source is not None else "—",
                kind="flow_book",
            )
        )
    opening_rows = tuple(
        QueryFlowRow(
            date=start,
            account=acct,
            subject=subj,
            currency=cur,
            amount=Decimal("0"),
            balance=amount,
            description="期初（流水账面）",
            source="—",
            kind="flow_book",
        )
        for (acct, subj, cur), amount in sorted(opening.items())
        if amount != 0
    )
    if order == "desc":
        changes.reverse()
    closing = tuple(
        QueryFlowRow(
            date=end,
            account=acct,
            subject=subj,
            currency=cur,
            amount=Decimal("0"),
            balance=amount,
            description="期末（流水账面）",
            source="—",
            kind="flow_book",
        )
        for (acct, subj, cur), amount in sorted(balances.items())
        if amount != 0
    )
    return QueryFlowResult(
        from_month=from_month,
        to_month=to_month,
        start=start,
        end=end,
        subject=subject,
        account=account,
        currency=currency,
        order=order,
        opening=opening_rows,
        changes=tuple(changes),
        closing=closing,
        ledger_source=None,
        analysis=analysis,
    )


def _money(value: Decimal) -> str:
    return format(value, "f")


def _render_flow_tui(
    result: QueryFlowResult, diagnostic: bool, max_width: int
) -> str:
    """TUI 流水排版：表头居中、表身列对齐，宽度超出由 TUI 横向滚动。"""

    from ..report import _pad, _width

    def center(text: str, width: int) -> str:
        gap = max(0, width - _width(text))
        return " " * (gap // 2) + text + " " * (gap - gap // 2)

    def table(headers, rows, aligns) -> list[str]:
        widths = [
            max([_width(headers[index]), *(_width(row[index]) for row in rows)])
            for index in range(len(headers))
        ]
        out = [
            "  "
            + "  ".join(
                center(headers[index], widths[index]) for index in range(len(headers))
            )
        ]
        for row in rows:
            out.append(
                "  "
                + "  ".join(
                    _pad(row[index], widths[index], right=aligns[index] == "right")
                    for index in range(len(headers))
                )
            )
        return out

    def account(row: QueryFlowRow) -> str:
        if row.kind == "flow_book":
            return f"{row.account}（流水账面）"
        return row.account

    def balance(row: QueryFlowRow) -> str:
        if row.kind == "flow_book":
            return f"{_money(row.balance)}（流水账面）"
        return _money(row.balance)

    title = result.subject or result.account or "全部"
    lines = [f"{result.start:%Y-%m-%d} ~ {result.end:%Y-%m-%d}  流水：{title}"]
    if diagnostic:
        lines.append(
            "待审诊断：以下流水来自未通过校验的计算，只用于定位问题，"
            "不能作为月报结论。"
        )
    lines.append("")
    lines.append("【期初】")
    if result.opening:
        rows = [
            (account(row), row.subject, row.currency, balance(row))
            for row in result.opening
        ]
        lines.extend(
            table(("账户", "用途", "币种", "余额"), rows, ("left", "left", "left", "right"))
        )
    else:
        lines.append("  （无）")
    lines.extend(["", "【逐笔变动】"])
    if result.changes:
        rows = [
            (
                f"{row.date:%Y-%m-%d}",
                account(row),
                row.subject,
                row.description,
                _money(row.amount),
                balance(row),
                row.source,
            )
            for row in result.changes
        ]
        lines.extend(
            table(
                ("日期", "账户", "用途", "摘要", "变动", "变动后余额", "来源"),
                rows,
                ("left", "left", "left", "left", "right", "right", "left"),
            )
        )
    else:
        lines.append("  （无）")
    lines.extend(["", "【期末】"])
    if result.closing:
        rows = [
            (account(row), row.subject, row.currency, balance(row))
            for row in result.closing
        ]
        lines.extend(
            table(("账户", "用途", "币种", "余额"), rows, ("left", "left", "left", "right"))
        )
    else:
        lines.append("  （无）")
    if any(
        row.kind == "flow_book"
        for row in (*result.opening, *result.changes, *result.closing)
    ):
        purchases = sum(
            (
                row.amount
                for row in result.changes
                if row.kind == "flow_book" and row.amount > 0
            ),
            Decimal("0"),
        )
        redemptions = -sum(
            (
                row.amount
                for row in result.changes
                if row.kind == "flow_book" and row.amount < 0
            ),
            Decimal("0"),
        )
        lines.extend(
            [
                "",
                f"流水账户合计：申购 {_money(purchases)}，赎回 {_money(redemptions)}",
                "注：标注「流水账面」的行是流水账户的累计申购/赎回金额，不是现金；",
                "    它与余额账户并列，用来回答“这笔钱买到哪个基金/产品去了”。",
            ]
        )
    return "\n".join(lines) + "\n"


def render_flow_text(
    result: QueryFlowResult, *, diagnostic: bool = False, max_width: int | None = None
) -> str:
    if max_width is not None:
        return _render_flow_tui(result, diagnostic, max_width)
    title = result.subject or result.account or "全部"
    lines = [
        f"{result.start:%Y-%m-%d} ~ {result.end:%Y-%m-%d}  流水：{title}",
    ]
    if diagnostic:
        lines.append(
            "待审诊断：以下流水来自未通过校验的计算，只用于定位问题，"
            "不能作为月报结论。"
        )
    lines.append("")
    def _account(row: QueryFlowRow) -> str:
        # 流水账户的余额是累计申购/赎回账面，不是现金，必须标出来。
        if row.kind == "flow_book":
            return f"{row.account}（流水账面）"
        return row.account

    def _balance(row: QueryFlowRow) -> str:
        if row.kind == "flow_book":
            return f"{_money(row.balance)}（流水账面）"
        return _money(row.balance)

    if result.opening:
        lines.append("【期初】")
        for row in result.opening:
            lines.append(
                f"  {_account(row)} / {row.subject} / {row.currency}  "
                f"{_balance(row)}"
            )
    else:
        lines.append("【期初】")
        lines.append("  （无）")
    lines.extend(["", "【逐笔变动】"])
    if result.changes:
        lines.append("  日期        账户  用途  摘要  变动  变动后余额  来源")
        for row in result.changes:
            lines.append(
                f"  {row.date:%Y-%m-%d}  {_account(row)}  {row.subject}  "
                f"{row.description}  {_money(row.amount)}  "
                f"{_balance(row)}  {row.source}"
            )
    else:
        lines.append("  （无）")
    lines.extend(["", "【期末】"])
    if result.closing:
        for row in result.closing:
            lines.append(
                f"  {_account(row)} / {row.subject} / {row.currency}  "
                f"{_balance(row)}"
            )
    else:
        lines.append("  （无）")
    if any(
        row.kind == "flow_book"
        for row in (*result.opening, *result.changes, *result.closing)
    ):
        purchases = sum(
            (
                row.amount
                for row in result.changes
                if row.kind == "flow_book" and row.amount > 0
            ),
            Decimal("0"),
        )
        redemptions = -sum(
            (
                row.amount
                for row in result.changes
                if row.kind == "flow_book" and row.amount < 0
            ),
            Decimal("0"),
        )
        lines.extend(
            [
                "",
                f"流水账户合计：申购 {_money(purchases)}，赎回 {_money(redemptions)}",
                "注：标注「流水账面」的行是流水账户的累计申购/赎回金额，不是现金；",
                "    它与余额账户并列，用来回答“这笔钱买到哪个基金/产品去了”。",
            ]
        )
    return "\n".join(lines) + "\n"


def result_to_dict(result: QueryFlowResult) -> dict:
    def rows(values):
        return [
            {
                "date": row.date.isoformat(),
                "account": row.account,
                "subject": row.subject,
                "currency": row.currency,
                "amount": format(row.amount, "f"),
                "balance": format(row.balance, "f"),
                "description": row.description,
                "source": row.source,
                "kind": row.kind,
            }
            for row in values
        ]

    return {
        "from": result.from_month,
        "to": result.to_month,
        "start": result.start.isoformat(),
        "end": result.end.isoformat(),
        "subject": result.subject,
        "account": result.account,
        "currency": result.currency,
        "status": result.analysis.status if result.analysis is not None else "certified",
        "issues": [
            {
                "code": issue.code,
                "source": str(issue.at) if issue.at is not None else None,
                "problem": issue.problem,
            }
            for issue in (result.analysis.issues if result.analysis is not None else ())
        ],
        "opening": rows(result.opening),
        "changes": rows(result.changes),
        "closing": rows(result.closing),
    }


def run_flow_query(
    config_path: Path,
    from_month: str,
    to_month: str,
    *,
    subject: str | None,
    account: str | None,
    currency: str | None,
    output_format: str,
    order: str = "desc",
) -> int:
    if not subject and not account:
        raise InputError("query flow 至少需要 --subject 或 --account")
    result = query_flow(
        config_path,
        from_month,
        to_month,
        subject=subject,
        account=account,
        currency=currency,
        order=order,
    )
    if not isinstance(result, QueryFlowResult):
        print(pending_text(result), end="")
        return 1
    pending = result.analysis is not None and result.analysis.status == "pending"
    if output_format == "json":
        print(json.dumps(result_to_dict(result), ensure_ascii=False, indent=2))
    else:
        if pending:
            print(pending_text(result.analysis), end="")
            print()
        print(render_flow_text(result, diagnostic=pending), end="")
    return 1 if pending else 0
