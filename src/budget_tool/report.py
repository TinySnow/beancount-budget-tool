"""把 `Analysis` 渲染成中文文本报告或待审清单。"""

import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from .audit import pending_text as _audit_pending
from .model import Analysis
from .warnings import build_advice, render_warnings


def _width(text: str) -> int:
    """按中日韩全角字符宽度计算显示宽度。"""

    return sum(2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in text)


def _pad(text: str, width: int, right: bool = False) -> str:
    padding = " " * max(0, width - _width(text))
    return padding + text if right else text + padding


def _money(value: Decimal) -> str:
    text = format(value, "f")
    if "." not in text:
        return text + ".00"
    whole, fraction = text.split(".", 1)
    if len(fraction) < 2:
        fraction += "0" * (2 - len(fraction))
    return f"{whole}.{fraction}"


def _table(headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    all_rows = [headers, *rows]
    widths = [max(_width(row[index]) for row in all_rows) for index in range(len(headers))]
    lines = []
    for index, row in enumerate(all_rows):
        cells = []
        for column, cell in enumerate(row):
            right = column == len(headers) - 1 and index > 0
            cells.append(_pad(cell, widths[column], right=right))
        lines.append("  " + "  ".join(cells))
    return lines


def _issue_text(issue) -> str:
    location = str(issue.at) if issue.at is not None else "未知位置"
    lines = [
        f"文件：{location}",
        f"问题：{issue.problem}",
        f"证据：{issue.evidence}",
        f"怎么改：{issue.fix}",
        f"改完预期：{issue.after}",
    ]
    lines.extend(issue.details)
    return "\n".join("   " + line for line in lines)


def _render_pending(analysis: Analysis) -> str:
    """待审清单统一交给 `audit.pending_text`，避免报告和 CLI 两套格式。"""

    return _audit_pending(analysis)


def _render_report(analysis: Analysis) -> str:
    config = analysis.config
    period_word = "区间" if analysis.mode == "range" else "本期"
    if analysis.mode == "salary":
        end_text = (
            f"{analysis.period_end:%Y-%m-%d}"
            if analysis.cap is not None and analysis.cap.end is not None
            else "未结束"
        )
        header = (
            f"{analysis.period_start:%Y-%m-%d} ~ {end_text} 发薪周期报告"
            f"（统计截止 {analysis.as_of:%Y-%m-%d}，{config.currency}）"
        )
    elif analysis.mode == "range":
        header = (
            f"{analysis.period_start:%Y-%m-%d} ~ {analysis.period_end:%Y-%m-%d} 区间报告"
            f"（统计截止 {analysis.as_of:%Y-%m-%d}，{config.currency}）"
        )
    else:
        header = (
            f"{analysis.period_start:%Y-%m} 预算报告"
            f"（自然月 {analysis.period_start:%Y-%m-%d} ~ {analysis.period_end:%Y-%m-%d}，"
            f"统计截止 {analysis.as_of:%Y-%m-%d}，{config.currency}）"
        )
    if analysis.mode == "range":
        cap_text = "不适用（区间报告不按月度或发薪周期考核）"
    elif analysis.cap is None:
        cap_text = "未开始"
    elif analysis.cap.end is None:
        cap_text = f"{analysis.cap.start:%Y-%m-%d} ~ 未结束（统计到 {analysis.as_of:%Y-%m-%d}）"
    else:
        cap_text = f"{analysis.cap.start:%Y-%m-%d} ~ {analysis.cap.end:%Y-%m-%d}"
    lines = [
        header,
        f"账本：{config.ledger}",
        f"限额周期：{cap_text}",
        "认证状态：已认证",
        "",
    ]

    totals = overview_totals(analysis)
    currency = totals.currency
    purpose_total = totals.purpose
    unbudgeted_total = totals.unbudgeted
    debt_total = totals.debt
    security_total = totals.securities_cost
    flow_total = totals.flow_book
    income_total = totals.income
    expense_total = totals.expense
    warning_count = totals.warning_count
    lines.extend(
        [
            "【总览】",
            f"  用途余额合计（{currency}）：{_money(purpose_total)}",
            f"  预算外余额（{currency}）：{_money(unbudgeted_total)}",
            f"  负债余额（{currency}）：{_money(debt_total)}",
            f"  证券持仓成本（{currency}）：{_money(security_total)}",
            f"  流水账面（{currency}）：{_money(flow_total)}",
            f"  {period_word}收入（{currency}）：{_money(income_total)}",
            f"  {period_word}消费（{currency}）：{_money(expense_total)}",
            f"  收支净额（{currency}）：{_money(income_total - expense_total)}",
            f"  警告：{warning_count} 项",
            "",
        ]
    )

    if analysis.mode == "range":
        lines.append("【区间用途变动】")
        movement_rows = [
            (
                row.subject,
                _money(row.opening),
                _money(row.net_allocation),
                _money(row.closing),
            )
            for row in analysis.range_movements
        ]
        if movement_rows:
            lines.extend(
                _table(("用途", "期初余额", "区间净划拨", "期末余额"), movement_rows)
            )
        else:
            lines.append("  （无）")
        lines.append(
            "  注：区间净划拨与月度增值目标同口径：收入分配和用途间划拨计入，"
            "消费/退款等调整不计入；区间报告不套用月度或发薪周期限额。"
        )
    else:
        if analysis.cap is None:
            lines.append("【限额目标】")
            lines.append("  周期未开始（budget.yml 里还没有 YYYY-MM-DD 周期键）")
        else:
            end_text = (
                f"{analysis.cap.end:%Y-%m-%d}"
                if analysis.cap.end is not None
                else "未结束"
            )
            lines.append("【限额目标】")
            lines.append(
                f"  限额周期：{analysis.cap.start:%Y-%m-%d} ~ {end_text}"
                f"（统计到 {analysis.as_of:%Y-%m-%d}）"
            )
            if analysis.limits:
                limit_rows = [
                    (
                        row.subject,
                        "—" if row.plan is None else _money(row.plan),
                        _money(row.carryover),
                        _money(row.spent),
                        "—" if row.theoretical is None else _money(row.theoretical),
                        _money(row.actual),
                        "—" if row.max_spendable is None else _money(row.max_spendable),
                        row.status,
                    )
                    for row in analysis.limits
                ]
                lines.extend(
                    _table(
                        ("科目", "计划上限", "结转", "本期已花", "理论剩余", "实际剩余", "最多可花", "状态"),
                        limit_rows,
                    )
                )
                notes = []
                for row in analysis.limits:
                    if row.overspend:
                        notes.append(f"超支：{row.subject} {_money(row.overspend)}")
                    if row.cash_shortfall:
                        notes.append(f"现金缺口：{row.subject} {_money(row.cash_shortfall)}")
                if notes:
                    lines.append("  " + "；".join(notes))
            else:
                lines.append("  （没有设上限的科目）")

        allocation_title = (
            "【增值目标（按自然月拆行）】"
            if analysis.mode == "salary"
            else "【增值目标（自然月）】"
        )
        lines.extend(["", allocation_title])
        if analysis.allocations:
            if analysis.mode == "salary":
                allocation_rows = [
                    (
                        row.month,
                        row.subject,
                        "—" if row.plan is None else _money(row.plan),
                        _money(row.actual),
                        "—" if row.difference is None else _money(row.difference),
                        _money(row.balance),
                        row.status,
                    )
                    for row in analysis.allocations
                ]
                lines.extend(
                    _table(
                        ("月份", "用途", "计划净划拨", "实际净划拨", "差额", "期末余额", "状态"),
                        allocation_rows,
                    )
                )
            else:
                allocation_rows = [
                    (
                        row.subject,
                        "—" if row.plan is None else _money(row.plan),
                        _money(row.actual),
                        "—" if row.difference is None else _money(row.difference),
                        _money(row.balance),
                        row.status,
                    )
                    for row in analysis.allocations
                ]
                lines.extend(
                    _table(
                        ("用途", "计划净划拨", "实际净划拨", "差额", "期末余额", "状态"),
                        allocation_rows,
                    )
                )
        else:
            lines.append("  （没有设增值目标的科目）")

    lines.extend(["", f"【{period_word}流量汇总】"])
    event_labels = {
        "income": "收入",
        "expense": "消费",
        "tracking": "追踪专题",
        "debt_borrowed": "借入",
        "debt_repaid": "还债",
    }
    summary: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for event in analysis.events:
        if analysis.period_start <= event.date <= analysis.as_of:
            if event.kind in event_labels:
                summary[(event.kind, event.currency)] += event.amount
    summary_rows = [
        (event_labels[kind], currency, _money(amount))
        for (kind, currency), amount in sorted(summary.items())
        if amount != 0
    ]
    lines.extend(
        _table(("类型", "币种", "金额"), summary_rows)
        if summary_rows
        else ["  （无）"]
    )

    lines.extend(["", f"【{period_word}流量】"])
    event_labels = {
        "income": "收入",
        "income_default": "默认收入",
        "expense_default": "默认消费",
        "expense": "消费",
        "tracking": "追踪专题",
        "debt_borrowed": "借入",
        "debt_repaid": "还债",
    }
    period_events = [
        event
        for event in analysis.events
        if analysis.period_start <= event.date <= analysis.as_of
        and event.kind not in {"income_default", "expense_default"}
    ]
    if period_events:
        event_rows = [
            (
                event.date.isoformat(),
                event_labels.get(event.kind, event.kind),
                event.subject,
                event.currency,
                _money(event.amount),
                str(event.source) if event.source is not None else "—",
            )
            for event in sorted(period_events, key=lambda item: (item.date, str(item.source or ""), item.kind))
        ]
        lines.extend(
            _table(
                ("日期", "类型", "科目", "币种", "金额", "来源"),
                event_rows,
            )
        )
    else:
        lines.append("  （无）")

    lines.extend(["", "【用途汇总】"])
    # 每个用途拆成「可支付现金 / 不可支付资产（证券按成本）/ 其他」三类，
    # 让用户一眼看出这份用途里有多少钱现在就能花、多少锁在持仓或流水里。
    purpose_totals: dict[tuple[str, str], list[Decimal]] = {}
    for row in analysis.balances:
        key = (row.currency, row.subject)
        values = purpose_totals.setdefault(
            key, [Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")]
        )
        rule = config.accounts.get(row.account)
        kind = rule.kind if rule is not None else "balance"
        payable = rule.payable if rule is not None else True
        values[0] += row.amount
        if kind == "securities":
            values[2] += row.amount
        elif kind == "flow":
            values[3] += row.amount
        elif payable:
            values[1] += row.amount
        else:
            values[3] += row.amount
    # 证券持仓按成本计入「不可支付资产」，流水账户计入「其他」；它们不在
    # 余额字典里，但同样属于某个用途，必须一起汇总才符合「用途余额」口径。
    for row in analysis.securities:
        key = (row.currency, row.fund)
        values = purpose_totals.setdefault(
            key, [Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")]
        )
        values[0] += row.cost
        values[2] += row.cost
    for row in analysis.flow_books:
        key = (row.currency, row.subject)
        values = purpose_totals.setdefault(
            key, [Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0")]
        )
        values[0] += row.amount
        values[3] += row.amount
    purpose_rows = [
        (
            item_currency,
            subject,
            _money(values[0]),
            _money(values[1]),
            _money(values[2]),
            _money(values[3]),
        )
        for (item_currency, subject), values in sorted(purpose_totals.items())
    ]
    lines.extend(
        _table(
            ("币种", "用途", "合计", "可支付现金", "不可支付资产", "其他"),
            purpose_rows,
        )
        if purpose_rows
        else ["  （无）"]
    )
    lines.append(
        "  注：证券按成本计入不可支付资产，不做市值估值；"
        "流水账户和其他不可支付账户计入“其他”（流水账面允许为负）。"
    )

    lines.extend(["", "【账户用途分布】"])
    balance_rows = [
        (row.account, row.currency, row.subject, _money(row.amount))
        for row in analysis.balances
    ]
    lines.extend(
        _table(("账户", "币种", "用途", "余额"), balance_rows)
        if balance_rows
        else ["  （无）"]
    )

    lines.extend(["", "【外币分区（原币）】"])
    foreign_rows: list[tuple[str, str, str, str, str]] = []
    currency = config.currency
    for row in analysis.balances:
        if row.currency != currency:
            foreign_rows.append(
                ("余额", row.account, row.subject, row.currency, _money(row.amount))
            )
    for row in analysis.expenses:
        if row.currency != currency:
            foreign_rows.append(
                ("消费", "—", row.subject, row.currency, _money(row.amount))
            )
    for row in analysis.tracking:
        if row.currency != currency:
            foreign_rows.append(
                ("追踪专题", "—", row.name, row.currency, _money(row.amount))
            )
    for row in analysis.debts:
        if row.currency != currency:
            foreign_rows.append(
                ("负债", "—", row.subject, row.currency, _money(row.amount))
            )
    for row in analysis.flow_books:
        if row.currency != currency:
            foreign_rows.append(
                ("流水账面", row.account, row.subject, row.currency, _money(row.amount))
            )
    for row in analysis.unbudgeted:
        if row.currency != currency:
            foreign_rows.append(
                ("预算外", row.account, "—", row.currency, _money(row.amount))
            )
    if foreign_rows:
        lines.extend(
            _table(("类型", "账户/科目", "用途/类别", "币种", "金额"), foreign_rows)
        )
        lines.append("  注：外币按原币列示，不折算为报告币种，不参与 CNY 目标。")
    else:
        lines.append("  （无）")

    lines.extend(["", "【证券持仓（按成本）】"])
    if analysis.securities:
        security_rows = [
            (
                row.account,
                row.symbol,
                row.fund,
                _money(row.quantity),
                _money(row.cost),
                _money(row.cost_unit),
            )
            for row in analysis.securities
        ]
        lines.extend(
            _table(
                ("账户", "代码", "用途", "数量", "成本", "成本单价"),
                security_rows,
            )
        )
        lines.append("  注：证券按成本列示，不做市值估值。")
    else:
        lines.append("  （无）")

    lines.extend(["", "【证券已实现盈亏】"])
    if analysis.securities_realized:
        realized_rows = [
            (
                row.account,
                row.symbol,
                row.fund,
                row.currency,
                _money(row.amount),
            )
            for row in analysis.securities_realized
        ]
        lines.extend(
            _table(("账户", "代码", "用途", "币种", "盈亏"), realized_rows)
        )
    else:
        lines.append("  （无）")

    lines.extend(["", "【流水账户】"])
    flow_books = {
        (row.account, row.subject, row.currency): row.amount
        for row in analysis.flow_books
    }
    purchases: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    redemptions: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    for event in analysis.flow_events:
        key = (event.account, event.subject, event.currency)
        if event.kind == "purchase":
            purchases[key] += event.amount
        else:
            redemptions[key] += event.amount
    flow_keys = sorted(set(flow_books) | set(purchases) | set(redemptions))
    if flow_keys:
        flow_rows = [
            (
                account,
                currency,
                subject,
                _money(flow_books.get((account, subject, currency), Decimal("0"))),
                _money(purchases.get((account, subject, currency), Decimal("0"))),
                _money(redemptions.get((account, subject, currency), Decimal("0"))),
            )
            for account, subject, currency in flow_keys
        ]
        lines.extend(
            _table(("账户", "币种", "用途", "累计账面", f"{period_word}申购", f"{period_word}赎回"), flow_rows)
        )
        if any(
            flow_books.get(key, Decimal("0")) < 0
            for key in flow_keys
        ):
            lines.append("  注：流水账户账面为负表示累计赎回/收益，不是余额账户现金透支。")
    else:
        lines.append("  （无）")

    lines.extend(["", "【用途不一致的资产转移】"])
    if analysis.transfer_mismatches:
        mismatch_rows = [
            (
                row.date.isoformat(),
                row.currency,
                row.from_account,
                row.to_account,
                _money(row.amount),
                "，".join(f"{item.name} {_money(item.amount)}" for item in row.from_slices),
                "，".join(f"{item.name} {_money(item.amount)}" for item in row.to_slices),
                str(row.source),
            )
            for row in analysis.transfer_mismatches
        ]
        lines.extend(
            _table(
                ("日期", "币种", "转出账户", "转入账户", "金额", "转出用途", "转入用途", "来源"),
                mismatch_rows,
            )
        )
    else:
        lines.append("  （无）")

    lines.extend(["", "【预算外】"])
    unbudgeted_rows = [
        (row.account, row.currency, _money(row.amount)) for row in analysis.unbudgeted
    ]
    lines.extend(
        _table(("账户", "币种", "金额"), unbudgeted_rows)
        if unbudgeted_rows
        else ["  （无）"]
    )

    if analysis.mode == "range":
        income_title = "【区间收入】"
    elif analysis.mode == "salary":
        income_title = "【本期收入（发薪周期）】"
    else:
        income_title = "【本期收入（自然月）】"
    income_by: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for event in analysis.events:
        if event.kind == "income" and analysis.period_start <= event.date <= analysis.as_of:
            income_by[(event.currency, event.subject)] += event.amount
    lines.extend(["", income_title])
    income_rows = [
        (currency, subject, _money(amount))
        for (currency, subject), amount in sorted(income_by.items())
        if amount != 0
    ]
    lines.extend(
        _table(("币种", "收入类别", "金额"), income_rows)
        if income_rows
        else ["  （无）"]
    )

    if analysis.mode == "range":
        expense_title = "【区间消费】"
    elif analysis.mode == "salary":
        expense_title = "【本期消费（发薪周期）】"
    else:
        expense_title = "【本期消费（自然月）】"
    lines.extend(["", expense_title])
    expense_totals: dict[str, Decimal] = defaultdict(Decimal)
    for row in analysis.expenses:
        expense_totals[row.currency] += row.amount
    expense_rows = [
        (
            row.currency,
            row.subject,
            _money(row.amount),
            "—"
            if expense_totals[row.currency] == 0
            else f"{row.amount / expense_totals[row.currency] * 100:.1f}%",
        )
        for row in analysis.expenses
    ]
    lines.extend(
        _table(("币种", "类别", "金额", "占比"), expense_rows)
        if expense_rows
        else ["  （无）"]
    )
    if expense_totals:
        lines.append(
            "  合计："
            + "；".join(
                f"{currency} {_money(amount)}"
                for currency, amount in sorted(expense_totals.items())
            )
        )

    lines.extend(["", "【追踪专题】"])
    tracking_rows = [
        (row.name, row.currency, _money(row.amount)) for row in analysis.tracking
    ]
    lines.extend(
        _table(("专题", "币种", "净额"), tracking_rows) if tracking_rows else ["  （无）"]
    )

    lines.extend(
        [
            "",
            f"【{period_word}负债】",
            f"  借入：{_money(analysis.debt_borrowed)} {config.currency}",
            f"  还债：{_money(analysis.debt_repaid)} {config.currency}",
        ]
    )
    debt_rows = [
        (row.subject, row.currency, _money(row.amount)) for row in analysis.debts
    ]
    if debt_rows:
        lines.append("  期末责任：")
        lines.extend(
            "  " + line for line in _table(("负债科目", "币种", "余额"), debt_rows)
        )
    else:
        lines.append("  期末责任：（无）")

    lines.extend(["", "【警告】"])
    warning_lines = render_warnings(analysis)
    if warning_lines:
        lines.extend(warning_lines)
    else:
        lines.append("  （无）")
    if analysis.transfer_mismatches:
        lines.append(
            f"  另：用途不一致的资产转移 {len(analysis.transfer_mismatches)} 笔，"
            "见上方明细（这是真实业务变更，不是记账错误）"
        )

    lines.extend(
        [
            "",
            "【默认值】",
            f"  默认收入用途：{config.income_purpose}",
            f"  默认支出用途：{config.expense_purpose}",
            f"  默认消费类别：{config.expense_category}",
            f"  默认收入类别：{config.income_category}",
            f"  {period_word}按默认收入类别归入：{_money(analysis.income_default)} {config.currency}",
            f"  {period_word}按默认消费类别归入：{_money(analysis.expense_default)} {config.currency}",
            "",
            "注：外币不折算、不参与报告币种目标；证券按成本列示，不做市值估值；"
            "报告、查询、导出与终端界面共用同一套计算。",
        ]
    )
    return "\n".join(lines) + "\n"



@dataclass(frozen=True)
class OverviewTotals:
    """总览的合计数字；文本报告和 JSON 导出共用这一份计算。"""

    currency: str
    purpose: Decimal
    unbudgeted: Decimal
    debt: Decimal
    securities_cost: Decimal
    flow_book: Decimal
    income: Decimal
    expense: Decimal
    warning_count: int


def overview_totals(analysis: Analysis) -> OverviewTotals:
    """从 `Analysis` 汇总总览数字，不重新遍历账本。"""

    currency = analysis.config.currency

    def total(rows, attribute: str) -> Decimal:
        return sum(
            (getattr(row, attribute) for row in rows if row.currency == currency),
            Decimal("0"),
        )

    def event_total(kind: str) -> Decimal:
        return sum(
            (
                event.amount
                for event in analysis.events
                if event.kind == kind
                and event.currency == currency
                and analysis.period_start <= event.date <= analysis.as_of
            ),
            Decimal("0"),
        )

    return OverviewTotals(
        currency=currency,
        purpose=total(analysis.balances, "amount"),
        unbudgeted=total(analysis.unbudgeted, "amount"),
        debt=total(analysis.debts, "amount"),
        securities_cost=total(analysis.securities, "cost"),
        flow_book=total(analysis.flow_books, "amount"),
        income=event_total("income"),
        expense=event_total("expense"),
        warning_count=len(build_advice(analysis)) + len(analysis.transfer_mismatches),
    )


def render(analysis: Analysis) -> str:
    """根据状态选择报告或待审清单；待审时不输出任何数字。"""

    if analysis.status == "pending":
        return _render_pending(analysis)
    return _render_report(analysis)


def report_sections(analysis: Analysis) -> tuple[tuple[str, str], ...]:
    """把已认证报告拆成（标题，正文）分区；总览包含报告头。"""

    text = _render_report(analysis)
    lines = text.splitlines()
    header: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    current: list[str] | None = None
    current_title = ""
    for line in lines:
        if line.startswith("【") and line.endswith("】"):
            if current is not None:
                sections.append((current_title, current))
            elif header:
                # 报告头保持单独处理，总览分区包含它。
                pass
            current_title = line[1:-1]
            current = [line]
        elif current is None:
            header.append(line)
        else:
            current.append(line)
    if current is not None:
        sections.append((current_title, current))
    result: list[tuple[str, str]] = []
    for title, body in sections:
        if title == "总览":
            result.append((title, "\n".join(header + body).strip("\n")))
        else:
            result.append((title, "\n".join(body).strip("\n")))
    return tuple(result)
