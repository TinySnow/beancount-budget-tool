"""把 `Analysis` 渲染成中文文本报告或待审清单。

报告先构造成结构化分区（`ReportSection`），再统一渲染；TUI 的
`report_sections` 直接取这份结构，不再按【】反解析文本。
"""

from __future__ import annotations

import unicodedata
from collections import defaultdict
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal

from .audit import pending_text
from .model import Analysis
from .warnings import build_advice, render_warnings

def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in text)

def _pad(text: str, width: int, right: bool = False) -> str:
    padding = " " * max(0, width - _width(text))
    return padding + text if right else text + padding

def _money(value: Decimal) -> str:
    text = format(value, "f")
    if "." not in text:
        return text + ".00"
    whole, fraction = text.split(".", 1)
    return f"{whole}.{fraction.ljust(2, '0')}"

# TUI 传入可用宽度；None 时保持命令行/导出的原有表格输出。
_MAX_WIDTH: ContextVar[int | None] = ContextVar("report_max_width", default=None)


def _wrap_text(text: str, width: int) -> list[str]:
    """按显示宽度折行，中文按两格宽计算。"""

    if width <= 0:
        return [text]
    lines: list[str] = []
    current = ""
    current_width = 0
    for char in text:
        char_width = _width(char)
        if current and current_width + char_width > width:
            lines.append(current)
            current, current_width = char, char_width
        else:
            current += char
            current_width += char_width
    lines.append(current)
    return lines


def _card_table(headers: tuple[str, ...], rows, max_width: int) -> list[str]:
    """放不下横向表格时，把每条记录改为对齐的“标签：值”卡片。"""

    label_width = max(_width(header + "：") for header in headers)
    lines: list[str] = []
    for row_index, row in enumerate(rows):
        if row_index:
            lines.append("")
        for header, cell in zip(headers, row):
            prefix = "  " + _pad(header + "：", label_width)
            chunks = _wrap_text(cell, max(8, max_width - _width(prefix)))
            lines.append(prefix + chunks[0])
            lines.extend(" " * _width(prefix) + chunk for chunk in chunks[1:])
    return lines



def _wrap_lines(text: str, max_width: int) -> str:
    """把非表格的长句也按宽度折行，并保留原有前导缩进。"""

    result: list[str] = []
    for line in text.splitlines():
        if _width(line) <= max_width or not line.strip():
            result.append(line)
            continue
        stripped = line.lstrip(" ")
        indent = line[: len(line) - len(stripped)]
        chunks = _wrap_text(stripped, max(8, max_width - _width(indent)))
        result.append(indent + chunks[0])
        result.extend(" " * _width(indent) + chunk for chunk in chunks[1:])
    return "\n".join(result)


def _table(headers: tuple[str, ...], rows) -> list[str]:
    all_rows = [headers, *rows]
    widths = [max(_width(row[i]) for row in all_rows) for i in range(len(headers))]
    natural_width = 2 + sum(widths) + 2 * (len(headers) - 1)
    max_width = _MAX_WIDTH.get()
    if max_width is not None and natural_width > max_width:
        return _card_table(headers, rows, max_width)
    return [
        "  " + "  ".join(
            _pad(cell, widths[i], right=(i == len(headers) - 1 and row_i > 0))
            for i, cell in enumerate(row)
        )
        for row_i, row in enumerate(all_rows)
    ]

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

    def rows_total(rows, attribute: str) -> Decimal:
        return sum((getattr(row, attribute) for row in rows if row.currency == currency), Decimal("0"))

    def event_total(kind: str) -> Decimal:
        return sum(
            (event.amount for event in analysis.events
             if event.kind == kind and event.currency == currency
             and analysis.period_start <= event.date <= analysis.as_of),
            Decimal("0"),
        )

    return OverviewTotals(
        currency=currency,
        purpose=rows_total(analysis.balances, "amount"),
        unbudgeted=rows_total(analysis.unbudgeted, "amount"),
        debt=rows_total(analysis.debts, "amount"),
        securities_cost=rows_total(analysis.securities, "cost"),
        flow_book=rows_total(analysis.flow_books, "amount"),
        income=event_total("income"),
        expense=event_total("expense"),
        warning_count=len(build_advice(analysis)) + len(analysis.transfer_mismatches),
    )

@dataclass(frozen=True)
class ReportSection:
    """一个报告分区：标题 + 正文行；渲染时统一加【】。"""

    title: str
    lines: tuple[str, ...]

    def text(self) -> str:
        return "\n".join((f"【{self.title}】", *self.lines))

@dataclass(frozen=True)
class ReportDocument:
    """报告头 + 结构化分区；文本渲染和 TUI 分区都从这里取。"""

    header: tuple[str, ...]
    sections: tuple[ReportSection, ...]

    def text(self) -> str:
        return "\n\n".join(["\n".join(self.header), *(s.text() for s in self.sections)]).rstrip() + "\n"

def _section(title: str, lines) -> ReportSection:
    return ReportSection(title, tuple(lines))

def _table_section(title, headers, rows, *, notes=(), empty="  （无）") -> ReportSection:
    lines = _table(headers, rows) if rows else [empty]
    return ReportSection(title, tuple(lines + list(notes)))

def _word(analysis: Analysis) -> str:
    return "区间" if analysis.mode == "range" else "本期"

def _header(analysis: Analysis) -> tuple[str, ...]:
    c = analysis.config
    if analysis.mode == "salary":
        end = f"{analysis.period_end:%Y-%m-%d}" if analysis.cap and analysis.cap.end else "未结束"
        title = (
            f"{analysis.period_start:%Y-%m-%d} ~ {end} 发薪周期报告"
            f"（统计截止 {analysis.as_of:%Y-%m-%d}，{c.currency}）"
        )
    elif analysis.mode == "range":
        title = (
            f"{analysis.period_start:%Y-%m-%d} ~ {analysis.period_end:%Y-%m-%d} 区间报告"
            f"（统计截止 {analysis.as_of:%Y-%m-%d}，{c.currency}）"
        )
    else:
        title = (
            f"{analysis.period_start:%Y-%m} 预算报告（自然月 "
            f"{analysis.period_start:%Y-%m-%d} ~ {analysis.period_end:%Y-%m-%d}，"
            f"统计截止 {analysis.as_of:%Y-%m-%d}，{c.currency}）"
        )
    if analysis.mode == "range":
        cap = "不适用（区间报告不按月度或发薪周期考核）"
    elif analysis.cap is None:
        cap = "未开始"
    elif analysis.cap.end is None:
        cap = f"{analysis.cap.start:%Y-%m-%d} ~ 未结束（统计到 {analysis.as_of:%Y-%m-%d}）"
    else:
        cap = f"{analysis.cap.start:%Y-%m-%d} ~ {analysis.cap.end:%Y-%m-%d}"
    return (title, f"账本：{c.ledger}", f"限额周期：{cap}", "认证状态：已认证")

def _overview_section(a: Analysis, t: OverviewTotals) -> ReportSection:
    c = t.currency
    return _section("总览", [
        f"  用途余额合计（{c}）：{_money(t.purpose)}", f"  预算外余额（{c}）：{_money(t.unbudgeted)}",
        f"  负债余额（{c}）：{_money(t.debt)}", f"  证券持仓成本（{c}）：{_money(t.securities_cost)}",
        f"  流水账面（{c}）：{_money(t.flow_book)}", f"  {_word(a)}收入（{c}）：{_money(t.income)}",
        f"  {_word(a)}消费（{c}）：{_money(t.expense)}", f"  收支净额（{c}）：{_money(t.income - t.expense)}",
        f"  警告：{t.warning_count} 项",
    ])

def _limit_section(a: Analysis) -> ReportSection:
    if a.cap is None:
        return _section("限额目标", ["  周期未开始（budget.yml 里还没有 YYYY-MM-DD 周期键）"])
    end = f"{a.cap.end:%Y-%m-%d}" if a.cap.end is not None else "未结束"
    lines = [f"  限额周期：{a.cap.start:%Y-%m-%d} ~ {end}（统计到 {a.as_of:%Y-%m-%d}）"]
    if not a.limits:
        return _section("限额目标", lines + ["  （没有设上限的科目）"])
    lines += _table(
        ("科目", "计划上限", "结转", "本期已花", "理论剩余", "实际剩余", "最多可花", "状态"),
        [(r.subject, "—" if r.plan is None else _money(r.plan), _money(r.carryover), _money(r.spent),
          "—" if r.theoretical is None else _money(r.theoretical), _money(r.actual),
          "—" if r.max_spendable is None else _money(r.max_spendable), r.status) for r in a.limits],
    )
    notes = [f"超支：{r.subject} {_money(r.overspend)}" for r in a.limits if r.overspend]
    notes += [f"现金缺口：{r.subject} {_money(r.cash_shortfall)}" for r in a.limits if r.cash_shortfall]
    if notes:
        lines.append("  " + "；".join(notes))
    return _section("限额目标", lines)

def _allocation_section(a: Analysis) -> ReportSection:
    title = "增值目标（按自然月拆行）" if a.mode == "salary" else "增值目标（自然月）"
    if not a.allocations:
        return _section(title, ["  （没有设增值目标的科目）"])
    if a.mode == "salary":
        rows = [(r.month, r.subject, "—" if r.plan is None else _money(r.plan), _money(r.actual),
                 "—" if r.difference is None else _money(r.difference), _money(r.balance), r.status)
                for r in a.allocations]
        headers = ("月份", "用途", "计划净划拨", "实际净划拨", "差额", "期末余额", "状态")
    else:
        rows = [(r.subject, "—" if r.plan is None else _money(r.plan), _money(r.actual),
                 "—" if r.difference is None else _money(r.difference), _money(r.balance), r.status)
                for r in a.allocations]
        headers = ("用途", "计划净划拨", "实际净划拨", "差额", "期末余额", "状态")
    return _table_section(title, headers, rows)

def _range_section(a: Analysis) -> ReportSection:
    rows = [(r.subject, _money(r.opening), _money(r.net_allocation), _money(r.closing)) for r in a.range_movements]
    return _table_section(
        "区间用途变动", ("用途", "期初余额", "区间净划拨", "期末余额"), rows,
        notes=("  注：区间净划拨与月度增值目标同口径：收入分配和用途间划拨计入，消费/退款等调整不计入；区间报告不套用月度或发薪周期限额。",),
    )

def _flow_summary_section(a: Analysis) -> ReportSection:
    labels = {"income": "收入", "expense": "消费", "tracking": "追踪专题", "debt_borrowed": "借入", "debt_repaid": "还债"}
    summary: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for e in a.events:
        if a.period_start <= e.date <= a.as_of and e.kind in labels:
            summary[(e.kind, e.currency)] += e.amount
    rows = [(labels[k], cur, _money(v)) for (k, cur), v in sorted(summary.items()) if v != 0]
    return _table_section(f"{_word(a)}流量汇总", ("类型", "币种", "金额"), rows)

def _flow_events_section(a: Analysis) -> ReportSection:
    labels = {"income": "收入", "expense": "消费", "tracking": "追踪专题", "debt_borrowed": "借入", "debt_repaid": "还债"}
    events = sorted((e for e in a.events if a.period_start <= e.date <= a.as_of and e.kind not in {"income_default", "expense_default"}),
                    key=lambda e: (e.date, str(e.source or ""), e.kind))
    rows = [(e.date.isoformat(), labels.get(e.kind, e.kind), e.subject, e.currency, _money(e.amount), str(e.source) if e.source is not None else "—") for e in events]
    return _table_section(f"{_word(a)}流量", ("日期", "类型", "科目", "币种", "金额", "来源"), rows)

def _purpose_section(a: Analysis) -> ReportSection:
    c = a.config
    totals: dict[tuple[str, str], list[Decimal]] = {}

    def bucket(key):
        return totals.setdefault(key, [Decimal("0")] * 4)

    for r in a.balances:
        v = bucket((r.currency, r.subject)); rule = c.accounts.get(r.account)
        kind = rule.kind if rule else "balance"; payable = rule.payable if rule else True
        v[0] += r.amount
        if kind == "securities":
            v[2] += r.amount
        elif kind == "flow" or not payable:
            v[3] += r.amount
        else:
            v[1] += r.amount
    for r in a.securities:
        v = bucket((r.currency, r.fund)); v[0] += r.cost; v[2] += r.cost
    for r in a.flow_books:
        v = bucket((r.currency, r.subject)); v[0] += r.amount; v[3] += r.amount
    rows = [(cur, sub, *(_money(x) for x in v)) for (cur, sub), v in sorted(totals.items())]
    return _table_section(
        "用途汇总", ("币种", "用途", "合计", "可支付现金", "不可支付资产", "其他"), rows,
        notes=("  注：证券按成本计入不可支付资产，不做市值估值；流水账户和其他不可支付账户计入“其他”（流水账面允许为负）。",),
    )

def _account_section(a: Analysis) -> ReportSection:
    return _table_section("账户用途分布", ("账户", "币种", "用途", "余额"),
                          [(r.account, r.currency, r.subject, _money(r.amount)) for r in a.balances])

def _foreign_section(a: Analysis) -> ReportSection:
    c = a.config.currency; rows = []
    rows += [("余额", r.account, r.subject, r.currency, _money(r.amount)) for r in a.balances if r.currency != c]
    rows += [("消费", "—", r.subject, r.currency, _money(r.amount)) for r in a.expenses if r.currency != c]
    rows += [("追踪专题", "—", r.name, r.currency, _money(r.amount)) for r in a.tracking if r.currency != c]
    rows += [("负债", "—", r.subject, r.currency, _money(r.amount)) for r in a.debts if r.currency != c]
    rows += [("流水账面", r.account, r.subject, r.currency, _money(r.amount)) for r in a.flow_books if r.currency != c]
    rows += [("预算外", r.account, "—", r.currency, _money(r.amount)) for r in a.unbudgeted if r.currency != c]
    return _table_section("外币分区（原币）", ("类型", "账户/科目", "用途/类别", "币种", "金额"), rows,
                          notes=("  注：外币按原币列示，不折算为报告币种，不参与 CNY 目标。",) if rows else ())

def _securities_section(a: Analysis) -> ReportSection:
    rows = [(r.account, r.symbol, r.fund, _money(r.quantity), _money(r.cost), _money(r.cost_unit)) for r in a.securities]
    return _table_section("证券持仓（按成本）", ("账户", "代码", "用途", "数量", "成本", "成本单价"), rows,
                          notes=("  注：证券按成本列示，不做市值估值。",) if rows else ())

def _realized_section(a: Analysis) -> ReportSection:
    return _table_section("证券已实现盈亏", ("账户", "代码", "用途", "币种", "盈亏"),
                          [(r.account, r.symbol, r.fund, r.currency, _money(r.amount)) for r in a.securities_realized])

def _flow_book_section(a: Analysis) -> ReportSection:
    books = {(r.account, r.subject, r.currency): r.amount for r in a.flow_books}
    buy: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal); sell: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    for e in a.flow_events:
        (buy if e.kind == "purchase" else sell)[(e.account, e.subject, e.currency)] += e.amount
    keys = sorted(set(books) | set(buy) | set(sell))
    rows = [(acc, cur, sub, _money(books.get((acc, sub, cur), Decimal("0"))), _money(buy.get((acc, sub, cur), Decimal("0"))), _money(sell.get((acc, sub, cur), Decimal("0")))) for acc, sub, cur in keys]
    notes = ("  注：流水账户账面为负表示累计赎回/收益，不是余额账户现金透支。",) if any(books.get(k, Decimal("0")) < 0 for k in keys) else ()
    return _table_section("流水账户", ("账户", "币种", "用途", "累计账面", f"{_word(a)}申购", f"{_word(a)}赎回"), rows, notes=notes)

def _mismatch_section(a: Analysis) -> ReportSection:
    rows = [(r.date.isoformat(), r.currency, r.from_account, r.to_account, _money(r.amount),
             "，".join(f"{i.name} {_money(i.amount)}" for i in r.from_slices),
             "，".join(f"{i.name} {_money(i.amount)}" for i in r.to_slices), str(r.source)) for r in a.transfer_mismatches]
    return _table_section("用途不一致的资产转移", ("日期", "币种", "转出账户", "转入账户", "金额", "转出用途", "转入用途", "来源"), rows)

def _unbudgeted_section(a: Analysis) -> ReportSection:
    return _table_section("预算外", ("账户", "币种", "金额"), [(r.account, r.currency, _money(r.amount)) for r in a.unbudgeted])

def _income_section(a: Analysis) -> ReportSection:
    title = "区间收入" if a.mode == "range" else ("本期收入（发薪周期）" if a.mode == "salary" else "本期收入（自然月）")
    by: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for e in a.events:
        if e.kind == "income" and a.period_start <= e.date <= a.as_of:
            by[(e.currency, e.subject)] += e.amount
    return _table_section(title, ("币种", "收入类别", "金额"), [(cur, sub, _money(v)) for (cur, sub), v in sorted(by.items()) if v != 0])

def _expense_section(a: Analysis) -> ReportSection:
    title = "区间消费" if a.mode == "range" else ("本期消费（发薪周期）" if a.mode == "salary" else "本期消费（自然月）")
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for r in a.expenses:
        totals[r.currency] += r.amount
    rows = [(r.currency, r.subject, _money(r.amount), "—" if totals[r.currency] == 0 else f"{r.amount / totals[r.currency] * 100:.1f}%") for r in a.expenses]
    lines = _table(("币种", "类别", "金额", "占比"), rows) if rows else ["  （无）"]
    if totals:
        lines.append("  合计：" + "；".join(f"{cur} {_money(v)}" for cur, v in sorted(totals.items())))
    return _section(title, lines)

def _tracking_section(a: Analysis) -> ReportSection:
    return _table_section("追踪专题", ("专题", "币种", "净额"), [(r.name, r.currency, _money(r.amount)) for r in a.tracking])

def _debt_section(a: Analysis) -> ReportSection:
    lines = [f"  借入：{_money(a.debt_borrowed)} {a.config.currency}", f"  还债：{_money(a.debt_repaid)} {a.config.currency}"]
    rows = [(r.subject, r.currency, _money(r.amount)) for r in a.debts]
    if rows:
        lines += ["  期末责任："] + ["  " + line for line in _table(("负债科目", "币种", "余额"), rows)]
    else:
        lines.append("  期末责任：（无）")
    return _section(f"{_word(a)}负债", lines)

def _warning_section(a: Analysis) -> ReportSection:
    lines = render_warnings(a) or ["  （无）"]
    if a.transfer_mismatches:
        lines.append(f"  另：用途不一致的资产转移 {len(a.transfer_mismatches)} 笔，见上方明细（这是真实业务变更，不是记账错误）")
    return _section("警告", lines)

def _defaults_section(a: Analysis) -> ReportSection:
    c = a.config
    return _section("默认值", [
        f"  默认收入用途：{c.income_purpose}", f"  默认支出用途：{c.expense_purpose}",
        f"  默认消费类别：{c.expense_category}", f"  默认收入类别：{c.income_category}",
        f"  {_word(a)}按默认收入类别归入：{_money(a.income_default)} {c.currency}",
        f"  {_word(a)}按默认消费类别归入：{_money(a.expense_default)} {c.currency}", "",
        "注：外币不折算、不参与报告币种目标；证券按成本列示，不做市值估值；报告、查询、导出与终端界面共用同一套计算。",
    ])

def build_report(analysis: Analysis) -> ReportDocument:
    """把已认证分析组织成结构化文档；所有分区只构建一次。"""

    sections = [_overview_section(analysis, overview_totals(analysis))]
    if analysis.mode == "range":
        sections.append(_range_section(analysis))
    else:
        sections += [_limit_section(analysis), _allocation_section(analysis)]
    sections += [
        _flow_summary_section(analysis), _flow_events_section(analysis), _purpose_section(analysis),
        _account_section(analysis), _foreign_section(analysis), _securities_section(analysis),
        _realized_section(analysis), _flow_book_section(analysis), _mismatch_section(analysis),
        _unbudgeted_section(analysis), _income_section(analysis), _expense_section(analysis),
        _tracking_section(analysis), _debt_section(analysis), _warning_section(analysis), _defaults_section(analysis),
    ]
    return ReportDocument(header=_header(analysis), sections=tuple(sections))

def render(analysis: Analysis) -> str:
    """根据状态选择报告或待审清单；待审时不输出任何数字。"""

    if analysis.status == "pending":
        return pending_text(analysis)
    return build_report(analysis).text()

def report_sections(analysis: Analysis, *, max_width: int | None = None) -> tuple[tuple[str, str], ...]:
    """返回（标题，文本）分区；总览包含报告头，结构来自同一份 ReportDocument。

    `max_width` 是 TUI 的可用字符宽度：表格放不下时改成分行对齐的卡片，
    不截断内容；不传时保持命令行报告的完整表格。
    """

    token = _MAX_WIDTH.set(max_width) if max_width is not None else None
    try:
        document = build_report(analysis)
    finally:
        if token is not None:
            _MAX_WIDTH.reset(token)
    result = []
    for section in document.sections:
        text = section.text()
        if section.title == "总览":
            text = "\n".join(document.header) + "\n\n" + text
        if max_width is not None:
            text = _wrap_lines(text, max_width)
        result.append((section.title, text))
    return tuple(result)
