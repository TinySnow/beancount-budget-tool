"""只读终端界面：配置、待审、报告三种状态，账本热更新。

设计边界：

- TUI 只读：不编辑账本、不写配置；唯一写操作是用户显式按键导出。
- 报告、待审、查询、导出都调用与 CLI 完全相同的函数，不另写计算。
- 每秒检查配置、预算和所有 `.bean` 文件的 mtime，变化后自动重算。
- 三种状态：`配置`、`待审`、`报告`；任意状态可随时切换。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from calendar import monthrange
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import ScrollableContainer
from textual.widgets import Header, Input, Static

from .audit import (
    certified_text,
    group_issues,
    issue_detail_text,
    issue_group,
    ordered_issues,
    pending_text,
)
from .config import load_config
from .engine import compute
from .errors import InputError
from .export import ExportError, export_text
from .model import Analysis
from .periods import cap_at, cycle_at
from .plan import load_plan
from .report import render, report_sections

#: 待审页每条摘要最多显示的字数，超出截断，完整内容按 Enter 查看。
_SUMMARY_WIDTH = 36


def month_shift(month: str, delta: int) -> str:
    """按自然月前后移动；保留 YYYY-MM 格式。"""

    year, month_number = (int(part) for part in month.split("-", 1))
    total = year * 12 + (month_number - 1) + delta
    new_year, new_month = divmod(total, 12)
    return f"{new_year:04d}-{new_month + 1:02d}"


def current_month() -> str:
    today = date.today()
    return f"{today:%Y-%m}"


def month_last_day(month: str) -> date:
    """返回某自然月的最后一天，作为工资周期模式的参考日。"""

    year, month_number = (int(part) for part in month.split("-", 1))
    return date(year, month_number, monthrange(year, month_number)[1])


def salary_cycle_start(plan, month: str) -> date | None:
    """返回某自然月内的工资周期起点；没有日期键时返回 None。

    保留旧语义供测试和外部调用；新的周期导航使用 `cycle_start_for_date`。
    """

    year, month_number = (int(part) for part in month.split("-", 1))
    starts = [
        rule.date
        for rule in plan.rules
        if not rule.is_month
        and (rule.date.year, rule.date.month) == (year, month_number)
    ]
    if starts:
        return max(starts)
    end = date(year, month_number, monthrange(year, month_number)[1])
    cap = cap_at(plan, end)
    if cap is not None and (cap.start.year, cap.start.month) == (year, month_number):
        return cap.start
    return None


def cycle_start_for_date(plan, reference: date) -> date | None:
    """返回参考日所在（或之前最近一个）发薪周期起点。

    工资拖欠时没有新的周期键，本周期一直开放，因此这里取「≤参考日的
    最后一个日期键」，不会编造未来发薪日。
    """

    date_rules = [rule.date for rule in plan.rules if not rule.is_month]
    prior = [item for item in date_rules if item <= reference]
    if not prior:
        return None
    return max(prior)


def cycle_dates(plan) -> tuple[date, ...]:
    """所有发薪周期起点，按日期升序。"""

    return tuple(
        sorted(rule.date for rule in plan.rules if not rule.is_month)
    )


def parse_jump(text: str) -> tuple[str, date | None]:
    """解析跳转输入：`YYYY-MM` 返回月份，`YYYY-MM-DD` 返回精确日期。"""

    value = text.strip()
    if not value:
        raise InputError("请输入月份 YYYY-MM 或日期 YYYY-MM-DD")
    try:
        if len(value) == 7:
            year, month_number = (int(part) for part in value.split("-", 1))
            if not 1 <= month_number <= 12:
                raise InputError(f"月份超出范围：{value}")
            date(year, month_number, 1)
            return value, None
        if len(value) == 10:
            parsed = date.fromisoformat(value)
            return f"{parsed:%Y-%m}", parsed
    except (ValueError, TypeError) as exc:
        raise InputError(f"无法识别的日期：{value}（用 YYYY-MM 或 YYYY-MM-DD）") from exc
    raise InputError(f"无法识别的日期：{value}（用 YYYY-MM 或 YYYY-MM-DD）")


def _range_token(value: str, *, is_end: bool) -> date:
    """解析一个区间端点：YYYY-MM / YYYY-MM-DD，也接受 23.7 这种简写。"""

    text = value.strip()
    match = re.fullmatch(r"(\d{2,4})[-.](\d{1,2})(?:[-.](\d{1,2}))?", text)
    if not match:
        raise InputError(f"无法识别的区间端点：{value}（用 YYYY-MM 或 YYYY-MM-DD）")
    year = int(match.group(1))
    if year < 100:
        year += 2000
    try:
        if match.group(3) is not None:
            return date(year, int(match.group(2)), int(match.group(3)))
        if is_end:
            return date(year, int(match.group(2)), monthrange(year, int(match.group(2)))[1])
        return date(year, int(match.group(2)), 1)
    except ValueError as exc:
        raise InputError(f"无效的区间端点：{value}") from exc


def parse_range_input(text: str) -> tuple[date, date]:
    """解析 TUI 区间输入，返回起止日期（终点按末月最后一天展开）。"""

    value = text.strip()
    if not value:
        raise InputError("请输入区间，例如 2023-07 2026-12")
    parts = [
        part
        for part in re.split(r"\s+|\s*[~～至到]\s*|\s*\.\.\s*", value)
        if part
    ]
    if len(parts) == 2:
        start, end = _range_token(parts[0], is_end=False), _range_token(parts[1], is_end=True)
    else:
        # 兼容 23.7-26.12、2023-07-2026-12 这种省略空格的简写。
        dot = re.fullmatch(
            r"(\d{2,4})[.](\d{1,2})\s*[-~～—–至到]\s*(\d{2,4})[.](\d{1,2})", value
        )
        month = re.fullmatch(r"(\d{4}-\d{2})\s*[-~～—–至到]\s*(\d{4}-\d{2})", value)
        if dot:
            start = _range_token(f"{dot.group(1)}.{dot.group(2)}", is_end=False)
            end = _range_token(f"{dot.group(3)}.{dot.group(4)}", is_end=True)
        elif month:
            start = _range_token(month.group(1), is_end=False)
            end = _range_token(month.group(2), is_end=True)
        else:
            raise InputError("区间格式不对：用 2023-07 2026-12 或 2023-07-01~2026-12-31")
    if start > end:
        raise InputError("区间起点不能晚于终点")
    return start, end


def render_config_summary(config) -> str:
    """配置状态页：展示生效的结构化配置，只读。

    只展示会影响计算口径的字段，不展示账本内容；路径用用户自己的路径。
    """

    accounts = config.accounts
    kinds: dict[str, int] = {}
    payable_false = 0
    for rule in accounts.values():
        kinds[rule.kind] = kinds.get(rule.kind, 0) + 1
        if not rule.payable:
            payable_false += 1
    lines = [
        "配置状态（只读）",
        "",
        "【输入】",
        f"  配置文件：{config.path}",
        f"  账本：{config.ledger}",
        f"  预算文件：{config.budgets}",
        f"  起算日：{config.cutover:%Y-%m-%d}",
        "",
        "【默认值】",
        f"  默认收入用途（DIBS）：{config.income_purpose}",
        f"  默认支出用途（DEBS）：{config.expense_purpose}",
        f"  默认消费类别：{config.expense_category}",
        f"  默认收入类别：{config.income_category}",
        "",
        "【报告口径】",
        f"  周期模式：{'按发薪周期' if config.cycle_mode == 'salary' else '按自然月'}",
        f"  报告币种：{config.currency}",
        f"  调试模式：{'开启' if config.debug else '关闭'}",
        "",
        "【账户声明】",
        f"  已声明账户：{len(accounts)} 个"
        f"（余额 {kinds.get('balance', 0)}、流水 {kinds.get('flow', 0)}、"
        f"证券 {kinds.get('securities', 0)}）",
        f"  不可支付账户：{payable_false} 个",
        f"  期初拆分条目：{len(config.opening)} 条",
    ]
    if config.conversions:
        symbols = "、".join(
            symbol for rule in config.conversions for symbol in rule.symbols
        )
        lines.append(f"  本金保全转换：{len(config.conversions)} 组（{symbols}）")
    lines.extend(
        [
            "",
            "【按键】",
            "  p 回到待审/报告；s 关闭配置；q 退出",
            "  配置和账本在外部编辑，保存后会自动重算。",
        ]
    )
    return "\n".join(lines)


def _short(text: str, width: int = _SUMMARY_WIDTH) -> str:
    """把一行摘要截断到指定宽度，避免待审列表被长句撑散。"""

    value = " ".join(text.split())
    if len(value) <= width:
        return value
    return value[: width - 1] + "…"


def pending_page_text(
    analysis: Analysis,
    *,
    group: str | None = None,
    index: int = 0,
    detail: bool = False,
) -> str:
    """待审状态页文本：修复计划 + 筛选 + 当前条目 + 完整建议。

    抽成纯函数，方便测试，也保证 CLI 和 TUI 的排序、分组、四段建议一致。
    """

    issues = tuple(analysis.issues)
    ordered = ordered_issues(analysis)
    if group is None:
        items = list(ordered)
    else:
        items = [
            issue for issue in ordered if issue_group(issue)[0] == group
        ]
        if not items and ordered:
            # 筛选键已失效（重算后根因变化），回退到全部。
            group = None
            items = list(ordered)
    if items:
        index = min(max(index, 0), len(items) - 1)
    else:
        index = 0

    as_of = getattr(analysis, "as_of", None)
    header = (
        f"{analysis.period_start:%Y-%m-%d} 待审清单"
        f"（共 {len(issues)} 条"
        + (f"，统计截止 {as_of:%Y-%m-%d}）" if as_of is not None else "）")
    )
    lines = [header, "", "【修复计划】"]
    groups = group_issues(analysis)
    for number, item in enumerate(groups, start=1):
        mark = ">" if group == item.key else " "
        lines.append(f" {mark} {number}. {item.label} · {item.count} 条")
    if not groups:
        lines.append("  （没有待审项）")
    lines.append("")

    label = "全部"
    if group is not None:
        label = next(
            (item.label for item in groups if item.key == group), group
        )
    lines.append(
        f"筛选：{label}（当前 {len(items)} 条 / 共 {len(issues)} 条）；"
        "t 切换根因，↑↓ 选择，Enter 查看完整建议"
    )
    lines.append("")

    if not items:
        lines.append("（当前筛选下没有待审项）")
        return "\n".join(lines)

    if detail:
        lines.append(issue_detail_text(items[index], index + 1, len(items)))
        return "\n".join(lines)

    lines.append("【待审条目】")
    for number, issue in enumerate(items, start=1):
        mark = ">" if number - 1 == index else " "
        location = str(issue.at) if issue.at is not None else "未知位置"
        lines.append(
            f" {mark} {number:>3}. [{issue.code}] {location}"
        )
        lines.append(f"      问题：{_short(issue.problem)}")
    return "\n".join(lines)


#: 按键在帮助页里的显示名；其余按键直接显示 Binding.key。
_KEY_DISPLAY = {
    "left": "←",
    "right": "→",
    "up": "↑",
    "down": "↓",
    "escape": "Esc",
    "enter": "Enter",
}


def _binding_display(binding) -> str:
    """返回一个按键在界面上的显示写法。"""

    if getattr(binding, "key_display", None):
        return str(binding.key_display)
    return _KEY_DISPLAY.get(binding.key, binding.key)


def render_help_text(bindings, context: str) -> str:
    """生成完整按键帮助页。

    直接遍历 `App.BINDINGS`，保证新增按键时帮助页不会漏项；每个按键都必须
    有描述（测试会检查）。
    """

    width = max(
        (len(_binding_display(binding)) for binding in bindings), default=4
    )
    lines = [
        "按键帮助（只读界面，不会修改账本）",
        "",
        f"当前：{context}",
        "输入框：回车确认，Esc 取消",
        "",
        "按键    作用",
    ]
    for binding in bindings:
        key = _binding_display(binding)
        lines.append(f"  {key:<{width}}  {binding.description}")
    lines.extend(
        [
            "",
            "说明：底部提示栏会按当前界面显示最常用的几个键；",
            "      本页列出全部按键，Esc 或 h 返回。",
        ]
    )
    return chr(10).join(lines)


@dataclass(frozen=True)
class PickOption:
    """流水选择器的一项：展示编号 + 标签 + 实际传入 query_flow 的值。"""

    number: int
    label: str
    value: str | None


def flow_picker_options(result) -> tuple[tuple[PickOption, ...], dict[str, tuple[PickOption, ...]]]:
    """从一次全量流水结果生成预算科目列表和各科目下的会计科目列表。

    列表只包含当前区间实际出现的账户，排序按名称稳定；account 列表的 0 号
    永远是不指定，保留来源和去向全部可见。
    """

    rows = (*result.opening, *result.changes, *result.closing)
    accounts: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        accounts[row.subject].add(row.account)
    change_counts = Counter((row.subject, row.account) for row in result.changes)
    subjects = sorted(accounts)
    subject_options = tuple(
        PickOption(index, f"{subject}（{len(accounts[subject])} 个账户）", subject)
        for index, subject in enumerate(subjects, start=1)
    )
    account_options: dict[str, tuple[PickOption, ...]] = {}
    for subject in subjects:
        account_options[subject] = (
            PickOption(0, "不指定（查看全部账户与来源去向）", None),
            *tuple(
                PickOption(
                    index,
                    f"{account}（{change_counts.get((subject, account), 0)} 笔变动）",
                    account,
                )
                for index, account in enumerate(sorted(accounts[subject]), start=1)
            ),
        )
    return subject_options, account_options


class _MainScroll(ScrollableContainer):
    """可双向滚动的正文容器；方向键统一交给 App 决定滚动还是切分区。"""

    BINDINGS = [
        Binding("up", "app.move_up", show=False),
        Binding("down", "app.move_down", show=False),
        Binding("left", "app.prev_section", show=False),
        Binding("right", "app.next_section", show=False),
    ]


class BudgetTui(App):
    """只读终端界面；不编辑账本，除显式导出外不写文件。"""

    TITLE = "Beancount 预算"
    CSS = """
    Screen { layout: vertical; }
    #main-pane { height: 1fr; }
    #body { padding: 1 2; width: 100%; color: $text; }
    #body.view-scroll-x { text-wrap: nowrap; width: auto; min-width: 100%; }
    /* 不同状态/分区用不同颜色；红色只保留给警告（超支、负余额）。 */
    #body.view-report { color: $text; }
    #body.view-limits { color: $success; }
    #body.view-allocations { color: $accent; }
    #body.view-securities { color: $primary; }
    #body.view-warning { color: $error; text-style: bold; }
    #body.view-pending { color: $warning; }
    #body.view-config { color: $accent; }
    #body.view-muted { color: $text-muted; }
    #body.view-help { color: $text; }
    #hints {
        /* 提示栏按内容自动换行，窄终端也能看全，最多占 3 行。 */
        height: auto;
        max-height: 3;
        padding: 0 1;
        background: $boost;
        color: $text-muted;
    }
    #action-input { display: none; }
    """
    BINDINGS = [
        Binding("q", "quit", "退出"),
        Binding("r", "reload", "重算"),
        Binding("p", "toggle_pending", "待审/报告"),
        Binding("s", "toggle_config", "配置"),
        Binding("c", "toggle_cycle", "自然月/工资周期"),
        Binding("h", "help", "帮助"),
        Binding("t", "filter_group", "筛选待审根因", show=False),
        Binding("f", "query_flow", "查流水", show=False),
        Binding("o", "toggle_order", "流水正序/倒序", show=False),
        Binding("a", "pick_account", "切换流水会计科目", show=False),
        Binding("y", "copy_view", "复制当前内容", show=False),
        Binding("e", "export", "导出", show=False),
        Binding("g", "goto_date", "跳转月份/日期", show=False),
        Binding("v", "toggle_range", "区间汇总", show=False),
        Binding("escape", "close_overlay", "返回/取消输入", show=False),
        Binding("enter", "open_detail", "查看/收起建议", show=False),
        Binding("left", "prev_section", "上一个报告分区", show=False),
        Binding("right", "next_section", "切换分区", key_display="←/→"),
        Binding("[", "prev_period", "上一个周期", show=False),
        Binding("]", "next_period", "切换周期", key_display="[/]"),
        Binding("up", "move_up", "选择待审条目/向上滚动", show=False),
        Binding("down", "move_down", "选择待审条目/向下滚动", show=False),
        Binding("shift+left", "scroll_left", "报告左右滑动", show=False),
        Binding("shift+right", "scroll_right", "报告左右滑动", show=False),
    ]

    def __init__(self, config_path: Path, month: str | None = None) -> None:
        super().__init__()
        self.config_path = Path(config_path)
        self.month = month or current_month()
        self._snapshot: dict[str, int] = {}
        self._show_pending = False
        self._show_config = False
        self._salary_cycle = False
        self._reference_date: date | None = None
        self._status = ""
        self._message = ""
        self._last_message = ""
        self._report = "载入中…"
        self._pending = "载入中…"
        self._config_text = "载入中…"
        self._sections: tuple[tuple[str, str], ...] = ()
        self._section_index = 0
        self._analysis: Analysis | None = None
        self._plan = None
        self._pending_group: str | None = None
        self._pending_index = 0
        self._pending_detail = False
        self._input_mode: str | None = None
        self._show_query = False
        self._show_help = False
        self._show_range = False
        self._range_start: date | None = None
        self._range_end: date | None = None
        self._query_text = ""
        self._query_subject = ""
        self._query_account: str | None = None
        self._query_result = None
        self._query_diagnostic = False
        self._query_order = "desc"
        self._query_start: date | None = None
        self._query_end: date | None = None
        self._query_return_pending = False
        self._report_order = "asc"
        self._body_text = ""
        self._pick_options: tuple[PickOption, ...] = ()
        self._pick_cursor = 0
        self._pick_kind: str | None = None
        self._pick_subject: str | None = None
        self._pick_snapshot: dict[str, int] | None = None
        self._flow_subject_options: tuple[PickOption, ...] = ()
        self._flow_account_options: dict[str, tuple[PickOption, ...]] = {}
        self._hints_text = ""

    def compose(self) -> ComposeResult:
        yield Header()
        with _MainScroll(id="main-pane"):
            yield Static("载入中…", id="body", markup=False)
        # 底部固定提示栏：每个界面都写明当前可用按键，不靠用户猜。
        yield Static("", id="hints", markup=False)
        yield Input(placeholder="预算科目，例如 生活费；回车查询，Esc 返回", id="action-input")

    def on_mount(self) -> None:
        self._snapshot = _snapshot(self.config_path)
        self.refresh_view()
        self.set_interval(1.0, self._poll)

    def _poll(self) -> None:
        current = _snapshot(self.config_path)
        if current != self._snapshot:
            self._snapshot = current
            self.refresh_view()

    # ------------------------------------------------------------ 计算与刷新

    def _reference(self) -> date:
        """工资周期模式的参考日：用户跳转过的日期，或当前月份最后一天。"""

        if self._reference_date is not None:
            return self._reference_date
        return month_last_day(self.month)

    def refresh_view(self) -> None:
        """读取输入并重算；任何错误都落到可读的界面文本。"""

        try:
            config = load_config(self.config_path)
            plan = load_plan(config.budgets)
        except InputError as error:
            self._report = f"配置错误：{error}"
            self._pending = "修好 config.yml / budget.yml 后自动重算。"
            self._config_text = self._report
            self._sections = ()
            self._status = "配置错误"
            self._update_view()
            return
        self._plan = plan
        self._config_text = render_config_summary(config)

        cycle_start: date | None = None
        if self._salary_cycle:
            cycle_start = cycle_start_for_date(plan, self._reference())
            if cycle_start is None:
                self._report = (
                    "还没有任何发薪周期键。\n\n"
                    "在 budget.yml 里写一个 `YYYY-MM-DD` 周期键，"
                    "或按 p 回报告状态改用自然月。"
                )
                self._pending = "没有可显示的工资周期。"
                self._status = "无周期"
                self._analysis = None
                self._update_view()
                return

        try:
            if self._show_range and self._range_start is not None and self._range_end is not None:
                analysis = compute(
                    self.config_path,
                    range_start=self._range_start.isoformat(),
                    range_end=self._range_end.isoformat(),
                    collect_all=True,
                )
            else:
                analysis = compute(
                    self.config_path,
                    None if self._salary_cycle else self.month,
                    cycle_start.isoformat() if cycle_start is not None else None,
                    collect_all=True,
                )
        except InputError as error:
            self._report = f"配置错误：{error}"
            self._pending = "修好配置后自动重算。"
            self._status = "配置错误"
            self._analysis = None
            self._update_view()
            return
        except Exception as error:  # 不让一次坏账本杀掉整个 TUI
            self._report = f"计算失败：{error}"
            self._pending = "修好账本后自动重算。"
            self._status = "计算失败"
            self._analysis = None
            self._update_view()
            return

        self._analysis = analysis
        status = "已认证" if analysis.status == "certified" else "待审"
        self._query_start = analysis.period_start
        self._query_end = analysis.as_of
        old_section = (
            self._sections[self._section_index][0]
            if self._sections and self._section_index < len(self._sections)
            else None
        )
        if analysis.status == "certified":
            self._sections = report_sections(analysis, order=self._report_order)
        else:
            self._sections = ()
        titles = [title for title, _text in self._sections]
        self._section_index = (
            titles.index(old_section) if old_section in titles else 0
        )
        self._report = render(analysis)
        self._pending = (
            pending_text(analysis)
            if analysis.status == "pending"
            else certified_text(analysis)
        )
        if status != self._status:
            self._show_pending = analysis.status == "pending"
        self._status = status
        self._clamp_pending()
        # 热更新时保留用户所在的配置/查询状态，只刷新数据。
        self._update_view()

    def _clamp_pending(self) -> None:
        """重算后把待审选择夹回有效范围。"""

        if self._analysis is None:
            return
        choices = {item.key for item in group_issues(self._analysis)}
        if self._pending_group is not None and self._pending_group not in choices:
            self._pending_group = None
        items = self._pending_items()
        if items:
            self._pending_index = min(self._pending_index, len(items) - 1)
        else:
            self._pending_index = 0

    def _pending_items(self):
        """当前筛选下的待审条目，顺序与待审页一致。"""

        if self._analysis is None:
            return []
        ordered = list(ordered_issues(self._analysis))
        if self._pending_group is None:
            return ordered
        return [
            issue
            for issue in ordered
            if issue_group(issue)[0] == self._pending_group
        ]

    def _update_view(self) -> None:
        """根据当前状态渲染正文，并更新底部按键提示。"""

        body_class = "view-report"
        if self._input_mode in {"flow_subject", "flow_account"}:
            text = self._picker_text()
            view = "选择预算科目" if self._input_mode == "flow_subject" else "选择会计科目"
        elif self._show_help:
            text = render_help_text(self.BINDINGS, self._context_label())
            view = "帮助"
            body_class = "view-help"
        elif self._show_query:
            text = self._query_text
            order_text = "正序" if self._query_order == "asc" else "倒序"
            view = f"流水 · {self._query_subject}（{order_text}）"
            body_class = "view-report view-scroll-x"
        elif self._show_config:
            text = self._config_text
            view = "配置"
            body_class = "view-config"
        elif self._show_pending and self._analysis is not None:
            text = pending_page_text(
                self._analysis,
                group=self._pending_group,
                index=self._pending_index,
                detail=self._pending_detail,
            )
            items = self._pending_items()
            if self._pending_detail:
                view = "待审 · 完整建议"
            elif items:
                view = f"待审（{self._pending_index + 1}/{len(items)}）"
            else:
                view = "待审"
            body_class = "view-pending"
        elif self._sections:
            section_title, text = self._sections[self._section_index]
            prefix = "区间报告" if self._show_range else "报告"
            view = (
                f"{prefix} · {section_title}"
                f"（{self._section_index + 1}/{len(self._sections)}）"
            )
            body_class = _section_class(section_title) + " view-scroll-x"
        else:
            text = self._report
            view = "区间报告" if self._show_range else "报告"
            body_class = "view-report view-scroll-x"
        self._body_text = text
        if self._message:
            text = f"{self._message}\n\n{text}"
            self._message = ""
        body = self.query_one("#body", Static)
        body.set_classes(body_class)
        body.update(text)
        # 每个界面都写清可用按键，底部固定显示，不随滚动消失。
        self._hints_text = self._hints_for_current_view()
        hints = self.query_one("#hints", Static)
        hints.update(self._hints_text)
        if self._show_range:
            mode = "区间"
            period_text = self._range_period_text()
        else:
            mode = "工资周期" if self._salary_cycle else "自然月"
            if self._salary_cycle:
                period_text = self._salary_period_text()
            else:
                period_text = self.month
        self.sub_title = f"{period_text} · {mode} · {self._status or '载入中'} · {view}"

    def _range_period_text(self) -> str:
        """区间视图的副标题：显示实际生效的起止和统计截止日。"""

        if self._analysis is not None and self._analysis.mode == "range":
            return (
                f"{self._analysis.period_start:%Y-%m-%d} ~ "
                f"{self._analysis.period_end:%Y-%m-%d}"
                f"（截止 {self._analysis.as_of:%Y-%m-%d}）"
            )
        if self._range_start and self._range_end:
            return f"{self._range_start:%Y-%m-%d} ~ {self._range_end:%Y-%m-%d}"
        return "区间"

    def _report_width(self) -> int:
        """TUI 正文可用宽度：扣掉 #body 左右 padding 和滚动条余量。"""

        return max(24, self.size.width - 6)

    def _flow_text(self, result, subject: str, account: str | None, pending: bool) -> str:
        """TUI 流水文本：宽表交给 ScrollableContainer 横向滚动。"""

        from .query import render_flow_text

        filter_line = f"预算科目：{subject} · 会计科目：{account or '不指定（全部）'}"
        return filter_line + "\n" + render_flow_text(
            result, diagnostic=pending, max_width=self._report_width()
        )

    def _context_label(self) -> str:
        """帮助页顶部的当前状态摘要。"""

        if self._show_range:
            mode = "区间"
            period_text = self._range_period_text()
        else:
            mode = "工资周期" if self._salary_cycle else "自然月"
            if self._salary_cycle:
                period_text = self._salary_period_text()
            else:
                period_text = self.month
        if self._show_query:
            place = f"流水 · {self._query_subject}"
        elif self._show_pending:
            place = "待审"
        elif self._sections:
            place = f"报告 · {self._sections[self._section_index][0]}"
        else:
            place = "报告"
        return f"{period_text} · {mode} · {self._status or '载入中'} · {place}"

    def _hints_for_current_view(self) -> str:
        """按当前界面返回一行按键提示。"""

        input_widget = self.query_one("#action-input", Input)
        if input_widget.display:
            if self._input_mode == "flow_account":
                return f"{input_widget.placeholder}    回车确认 · ↑/↓ 选择 · Esc 返回预算科目"
            if self._input_mode == "flow_subject":
                return f"{input_widget.placeholder}    回车确认 · ↑/↓ 选择 · Esc 取消"
            return f"{input_widget.placeholder}    回车确认 · Esc 取消"
        if self._show_help:
            return "Esc 或 h 返回 · y 复制 · q 退出"
        if self._show_query:
            order_text = "正序" if self._query_order == "asc" else "倒序"
            return (
                f"←/→ 左右滑动 · o 切换正序/倒序（当前 {order_text}） · a 切换会计科目 · "
                "y 复制整份流水 · f 再查一个预算科目 · Esc 返回 · h 全部按键 · q 退出"
            )
        if self._show_config:
            return (
                "s 或 Esc 关闭配置 · p 待审/报告 · f 查流水 · v 区间 · "
                "y 复制页面 · r 重算 · h 全部按键 · q 退出"
            )
        if self._show_pending and self._analysis is not None:
            items = self._pending_items()
            if self._pending_detail:
                return (
                    "↑/↓ 切换条目 · Enter 收起完整建议 · Esc 返回 · "
                    "f 查流水 · h 全部按键"
                )
            position = f"（{self._pending_index + 1}/{len(items)}）" if items else ""
            return (
                f"↑/↓ 选择{position} · Enter 完整建议 · t 筛选根因 · "
                "f 查流水 · e 导出待审 · y 复制当前页 · p 报告 · s 配置 · "
                "v 区间 · r 重算 · h 全部按键 · q 退出"
            )
        if self._show_range:
            total = len(self._sections)
            position = f"（{self._section_index + 1}/{total}）" if total else ""
            return (
                f"←/→ 分区{position} · Shift+←/→ 左右滑 · v 重选区间 · Esc 返回月报/周期 · "
                "o 正/倒序 · p 待审 · e 导出 · f 查流水 · y 复制本分区 · r 重算 · h 全部按键 · q 退出"
            )
        total = len(self._sections)
        position = (
            f"（{self._section_index + 1}/{total}）" if total else ""
        )
        return (
            f"←/→ 分区{position} · Shift+←/→ 左右滑 · [/] 周期 · g 跳日期 · v 区间 · o 正/倒序 · p 待审 · "
            "e 导出 · f 查流水 · y 复制本分区 · s 配置 · c 周期模式 · r 重算 · h 全部按键 · q 退出"
        )

    def _salary_period_text(self) -> str:
        """工资周期模式下标题里的周期区间。"""

        if self._plan is None:
            return self.month
        start = cycle_start_for_date(self._plan, self._reference())
        if start is None:
            return self.month
        cap = cycle_at(self._plan, start)
        if cap is None or cap.end is None:
            return f"{start:%Y-%m-%d} ~ 未结束"
        return f"{start:%Y-%m-%d} ~ {cap.end:%Y-%m-%d}"

    def _set_message(self, message: str) -> None:
        self._message = message
        self._last_message = message
        self._update_view()

    # ------------------------------------------------------------ 状态切换

    def action_toggle_pending(self) -> None:
        self._show_help = False
        self._show_config = False
        self._show_query = False
        if self._analysis is not None and self._analysis.status == "pending":
            self._show_pending = True
        else:
            self._show_pending = not self._show_pending
        self._pending_detail = False
        self._update_view()

    def action_help(self) -> None:
        """打开/关闭完整按键帮助页。"""

        self._show_help = not self._show_help
        self._update_view()

    def action_toggle_config(self) -> None:
        self._show_help = False
        self._show_config = not self._show_config
        self._show_query = False
        self._update_view()

    def action_close_overlay(self) -> None:
        input_widget = self.query_one("#action-input", Input)
        if input_widget.display:
            if self._input_mode == "flow_account":
                # 第二步 Esc 回到第一步，不丢失已经生成的列表快照。
                self._pick_kind = "subject"
                self._pick_options = self._flow_subject_options
                self._pick_cursor = next(
                    (index for index, option in enumerate(self._pick_options)
                     if option.value == self._pick_subject),
                    0,
                )
                self._input_mode = "flow_subject"
                input_widget.value = ""
                input_widget.placeholder = "输入预算科目编号"
                input_widget.focus()
                self._update_view()
                return
            if self._input_mode == "flow_subject":
                self._clear_picker()
                self._update_view()
                return
            input_widget.display = False
            self._input_mode = None
            input_widget.value = ""
            self.query_one("#main-pane").focus()
            self._update_view()
            return
        if self._show_help:
            self._show_help = False
            self._update_view()
            return
        if self._pending_detail:
            self._pending_detail = False
            self._update_view()
            return
        if self._show_query:
            self.action_close_query()
            return
        if self._show_config:
            self._show_config = False
            self._update_view()
            return
        if self._show_range:
            self._show_range = False
            self._show_pending = False
            self.refresh_view()

    def action_open_detail(self) -> None:
        if self._show_help:
            return
        if self._show_pending and self._analysis is not None:
            self._pending_detail = not self._pending_detail
            self._update_view()

    # ------------------------------------------------------------ 分区与周期

    def action_next_section(self) -> None:
        if self._show_query:
            self.query_one("#main-pane").scroll_relative(x=8, animate=False)
            return
        self._show_help = False
        if self._sections and not self._show_pending and not self._show_config:
            self._section_index = (self._section_index + 1) % len(self._sections)
            self._update_view()
            self.query_one("#main-pane").scroll_to(x=0, animate=False)

    def action_prev_section(self) -> None:
        if self._show_query:
            self.query_one("#main-pane").scroll_relative(x=-8, animate=False)
            return
        self._show_help = False
        if self._sections and not self._show_pending and not self._show_config:
            self._section_index = (self._section_index - 1) % len(self._sections)
            self._update_view()
            self.query_one("#main-pane").scroll_to(x=0, animate=False)

    def action_scroll_left(self) -> None:
        self.query_one("#main-pane").scroll_relative(x=-8, animate=False)

    def action_scroll_right(self) -> None:
        self.query_one("#main-pane").scroll_relative(x=8, animate=False)

    def action_move_up(self) -> None:
        if self._input_mode in {"flow_subject", "flow_account"} and self._pick_options:
            if self._pick_cursor > 0:
                self._pick_cursor -= 1
            self._update_view()
            return
        if self._show_pending and self._analysis is not None:
            if self._pending_index > 0:
                self._pending_index -= 1
            self._update_view()
            return
        self.query_one("#main-pane").scroll_up()

    def action_move_down(self) -> None:
        if self._input_mode in {"flow_subject", "flow_account"} and self._pick_options:
            if self._pick_cursor + 1 < len(self._pick_options):
                self._pick_cursor += 1
            self._update_view()
            return
        if self._show_pending and self._analysis is not None:
            items = self._pending_items()
            if self._pending_index + 1 < len(items):
                self._pending_index += 1
            self._update_view()
            return
        self.query_one("#main-pane").scroll_down()

    def action_filter_group(self) -> None:
        self._show_help = False
        """在「全部」和各根因组之间循环切换筛选。"""

        if self._analysis is None or self._analysis.status != "pending":
            return
        self._show_pending = True
        keys = [None, *(item.key for item in group_issues(self._analysis))]
        try:
            position = keys.index(self._pending_group)
        except ValueError:
            position = 0
        self._pending_group = keys[(position + 1) % len(keys)]
        self._pending_index = 0
        self._pending_detail = False
        self._update_view()

    def action_prev_period(self) -> None:
        self._show_help = False
        self._show_range = False
        if self._salary_cycle:
            self._jump_cycle(-1)
        else:
            self.month = month_shift(self.month, -1)
            self._reference_date = None
            self.refresh_view()

    def action_next_period(self) -> None:
        self._show_help = False
        self._show_range = False
        if self._salary_cycle:
            self._jump_cycle(1)
        else:
            self.month = month_shift(self.month, 1)
            self._reference_date = None
            self.refresh_view()

    def _jump_cycle(self, delta: int) -> None:
        """按发薪周期前后跳转；工资拖欠时停留在当前开放周期。"""

        if self._plan is None:
            return
        dates = cycle_dates(self._plan)
        if not dates:
            self._set_message("budget.yml 里没有发薪周期键")
            return
        current = cycle_start_for_date(self._plan, self._reference())
        if current is None:
            current = dates[0]
            self._reference_date = current
            self.refresh_view()
            return
        if current in dates:
            position = dates.index(current) + delta
            if 0 <= position < len(dates):
                self._reference_date = dates[position]
                self.month = f"{dates[position]:%Y-%m}"
                self.refresh_view()
                return
        self._set_message("已经到最早/最晚的工资周期")

    def action_toggle_cycle(self) -> None:
        self._show_help = False
        self._show_range = False
        self._salary_cycle = not self._salary_cycle
        if self._salary_cycle:
            self._reference_date = month_last_day(self.month)
        self.refresh_view()

    def action_toggle_range(self) -> None:
        """打开区间输入；输入起止后可查看跨月/跨周期的总体情况。"""

        self._show_help = False
        self._open_input(
            "range", "区间起止，例如 2023-07 2026-12 或 2023-07-01~2026-12-31"
        )

    def action_goto_date(self) -> None:
        self._show_help = False
        self._show_range = False
        self._open_input("date", "输入月份 YYYY-MM 或日期 YYYY-MM-DD，回车跳转")

    def action_reload(self) -> None:
        self._snapshot = _snapshot(self.config_path)
        self.refresh_view()

    # ------------------------------------------------------------ 导出

    def _copy_text(self, text: str) -> None:
        """写系统剪贴板：macOS 用 pbcopy，其他平台用终端的 OSC 52。"""

        if sys.platform == "darwin":
            try:
                subprocess.run(
                    ["pbcopy"], input=text, text=True, check=True, timeout=5
                )
            except (OSError, subprocess.SubprocessError):
                pass
            else:
                self._clipboard = text
                return
        self.copy_to_clipboard(text)

    def action_copy_view(self) -> None:
        """复制当前整块内容（纯文本，不含 TUI 边框或被裁剪的可视文本）。"""

        text = self._body_text
        if not text.strip():
            self._set_message("当前没有可复制的内容")
            return
        self._copy_text(text)
        lines = text.count("\n") + 1
        self._set_message(f"已复制当前内容（{lines} 行）")

    def action_export(self) -> None:
        self._show_help = False
        self._open_input(
            "export", "输入导出路径（.json / .csv，其他按文本），回车导出"
        )

    def _do_export(self, path_text: str) -> None:
        """TUI 导出走和 CLI 相同的 `export_text`。"""

        if not path_text.strip():
            self._set_message("导出已取消：路径为空")
            return
        target = Path(path_text.strip()).expanduser()
        suffix = target.suffix.lower()
        fmt = "json" if suffix == ".json" else "csv" if suffix == ".csv" else "text"
        kind = "issues" if self._show_pending else "report"
        if self._analysis is None:
            self._set_message("导出失败：还没有计算结果")
            return
        try:
            export_text(
                self._analysis,
                kind,
                fmt,
                pending=self._show_pending,
                path=target,
            )
        except ExportError as error:
            self._set_message(f"导出失败：{error}")
            return
        self._set_message(f"已导出：{target}")

    # ------------------------------------------------------------ 查流水

    def _fetch_flow(self, subject: str | None = None, account: str | None = None):
        """用与 CLI 相同的 query_flow 计算一次；调用方负责判断返回类型。"""

        from .query import query_flow

        if self._query_start is None or self._query_end is None:
            raise InputError("还没有可查询的报告区间")
        return query_flow(
            self.config_path,
            self._query_start.isoformat(),
            self._query_end.isoformat(),
            subject=subject,
            account=account,
            order=self._query_order,
        )

    def action_query_flow(self) -> None:
        """查流水第一步：列出当前区间可查的预算科目。"""

        self._show_help = False
        self._query_return_pending = self._show_pending
        from .query import QueryFlowResult

        try:
            result = self._fetch_flow()
        except InputError as error:
            self._set_message(f"查询失败：{error}")
            return
        if not isinstance(result, QueryFlowResult):
            self._set_message("当前状态无法列出流水科目；先修好待审项或等待数据")
            return
        subjects, accounts = flow_picker_options(result)
        if not subjects:
            self._set_message("这个区间没有可查的预算科目流水")
            return
        self._flow_subject_options = subjects
        self._flow_account_options = accounts
        self._open_subject_picker(self._query_subject or None)

    def _open_subject_picker(self, default_subject: str | None = None) -> None:
        self._pick_kind = "subject"
        self._pick_options = self._flow_subject_options
        self._pick_subject = None
        self._pick_cursor = next(
            (index for index, option in enumerate(self._pick_options) if option.value == default_subject),
            0,
        )
        self._pick_snapshot = dict(self._snapshot)
        self._input_mode = "flow_subject"
        self._open_input(
            "flow_subject",
            "输入预算科目编号",
        )

    def _open_account_picker(self, subject: str, default_account: str | None = None) -> None:
        self._pick_kind = "account"
        self._pick_subject = subject
        self._pick_options = self._flow_account_options.get(subject, ())
        self._pick_cursor = next(
            (index for index, option in enumerate(self._pick_options) if option.value == default_account),
            0,
        )
        self._pick_snapshot = dict(self._snapshot)
        self._open_input(
            "flow_account",
            "输入会计科目编号（0=不指定）",
        )

    def _picker_text(self) -> str:
        if self._pick_kind == "subject":
            title = f"查流水 · 预算科目（{self._query_start:%Y-%m-%d} ~ {self._query_end:%Y-%m-%d}）"
        else:
            title = f"查流水 · {self._pick_subject} · 会计科目"
        lines = [title, "", "↑/↓ 选择，输入数字后回车；空回车选中高亮项。", ""]
        for index, option in enumerate(self._pick_options):
            marker = ">" if index == self._pick_cursor else " "
            lines.append(f" {marker} {option.number}  {option.label}")
        if self._pick_kind == "account":
            lines.extend(["", "0 = 不指定；保留该预算科目的全部账户流水。"])
        return "\n".join(lines)

    def _clear_picker(self) -> None:
        widget = self.query_one("#action-input", Input)
        widget.display = False
        widget.value = ""
        self._input_mode = None
        self._pick_kind = None
        self._pick_subject = None
        self._pick_options = ()
        self._pick_snapshot = None
        self.query_one("#main-pane").focus()

    def _submit_pick(self, text: str) -> None:
        if self._pick_snapshot != self._snapshot:
            self._clear_picker()
            self._set_message("账本已变化，请重新按 f 查流水")
            return
        raw = text.strip()
        option: PickOption | None = None
        if raw.isdigit():
            number = int(raw)
            option = next((item for item in self._pick_options if item.number == number), None)
        elif raw:
            option = next((item for item in self._pick_options if item.value == raw), None)
        elif 0 <= self._pick_cursor < len(self._pick_options):
            option = self._pick_options[self._pick_cursor]
        if option is None:
            numbers = [item.number for item in self._pick_options]
            widget = self.query_one("#action-input", Input)
            widget.value = ""
            if numbers:
                self._set_message(f"请输入编号或名称：可选 {min(numbers)} ~ {max(numbers)}")
            return
        if self._pick_kind == "subject":
            self._pick_subject = option.value
            self._open_account_picker(option.value or "")
            return
        subject = self._pick_subject
        self._clear_picker()
        self._run_query(subject or "", option.value)

    def _open_input(self, mode: str, placeholder: str) -> None:
        self._input_mode = mode
        widget = self.query_one("#action-input", Input)
        widget.placeholder = placeholder
        widget.value = ""
        widget.display = True
        widget.focus()
        # 提示栏同步显示“回车确认 / Esc 取消”。
        self._update_view()

    def action_pick_account(self) -> None:
        """在流水结果页重新打开第二步的会计科目选择，0 保留全量。"""

        self._show_help = False
        if not self._show_query or not self._query_subject:
            self._set_message("a 只在查流水结果页可用")
            return
        from .query import QueryFlowResult

        try:
            result = self._fetch_flow(self._query_subject)
        except InputError as error:
            self._set_message(f"查询失败：{error}")
            return
        if not isinstance(result, QueryFlowResult):
            self._set_message("当前状态无法切换会计科目")
            return
        self._flow_subject_options, self._flow_account_options = flow_picker_options(result)
        if self._query_subject not in self._flow_account_options:
            self._set_message("这个预算科目已经不可查，请重新按 f 选择")
            return
        self._open_account_picker(self._query_subject, self._query_account)

    def action_toggle_order(self) -> None:
        """切换当前页面的正序/倒序。

        流水结果页重跑 query_flow；报告页把所有表格的数据行倒序或恢复，
        表头、说明和警告文字保持不动。这样每个长表格都能直接翻到另一端。
        """

        self._show_help = False
        if self._show_query and self._query_subject:
            self._query_order = "asc" if self._query_order == "desc" else "desc"
            self._run_query(self._query_subject, self._query_account)
            order_text = "正序" if self._query_order == "asc" else "倒序"
            self._set_message(f"流水已切换为{order_text}")
            return
        if (
            self._analysis is not None
            and self._analysis.status == "certified"
            and self._sections
            and not self._show_pending
            and not self._show_config
        ):
            self._report_order = "desc" if self._report_order == "asc" else "asc"
            old_section = self._sections[self._section_index][0]
            self._sections = report_sections(
                self._analysis, order=self._report_order
            )
            titles = [title for title, _text in self._sections]
            self._section_index = (
                titles.index(old_section) if old_section in titles else 0
            )
            self._update_view()
            self.query_one("#main-pane").scroll_to(x=0, y=0, animate=False)
            order_text = "正序" if self._report_order == "asc" else "倒序"
            self._set_message(f"报告列表已切换为{order_text}")
            return
        self._set_message("当前页面没有可切换正倒序的列表")

    def _run_query(self, subject: str, account: str | None = None) -> None:
        if not subject or self._query_start is None or self._query_end is None:
            self.action_close_query()
            return
        from .query import QueryFlowResult, query_flow, render_flow_text

        try:
            result = query_flow(
                self.config_path,
                self._query_start.isoformat(),
                self._query_end.isoformat(),
                subject=subject,
                account=account,
                order=self._query_order,
            )
        except InputError as error:
            self._query_text = f"查询失败：{error}"
        else:
            if isinstance(result, QueryFlowResult):
                pending = (
                    result.analysis is not None
                    and result.analysis.status == "pending"
                )
                self._query_result = result
                self._query_diagnostic = pending
                self._query_text = self._flow_text(
                    result, subject, account, pending
                )
            else:
                self._query_result = None
                self._query_text = "查询失败：没有可用结果"
        self._show_query = True
        self._show_config = False
        self._query_subject = subject
        self._query_account = account
        self._update_view()
        self.query_one("#main-pane").scroll_to(x=0, y=0, animate=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "action-input":
            return
        text = event.value
        mode = self._input_mode
        if mode in {"flow_subject", "flow_account"}:
            self._submit_pick(text)
            return
        event.input.display = False
        self._input_mode = None
        self.query_one("#main-pane").focus()
        if mode == "range":
            try:
                start, end = parse_range_input(text)
            except (InputError, ValueError) as error:
                self._set_message(f"区间错误：{error}")
                return
            self._range_start = start
            self._range_end = end
            self._show_range = True
            self._show_query = False
            self._show_pending = False
            self.refresh_view()
            self._set_message(
                f"区间：{start:%Y-%m-%d} ~ {end:%Y-%m-%d}"
            )
        elif mode == "date":
            try:
                month, exact = parse_jump(text)
            except (InputError, ValueError) as error:
                self._set_message(f"跳转失败：{error}")
                return
            self.month = month
            self._reference_date = exact
            self.refresh_view()
            self._set_message(f"已跳转到 {exact.isoformat() if exact else month}")
        elif mode == "export":
            self._do_export(text)

    def action_close_query(self) -> None:
        self._show_query = False
        self._show_pending = self._query_return_pending
        self._update_view()
        self.query_one("#main-pane").scroll_to(x=0, y=0, animate=False)


def _section_class(title: str) -> str:
    """把报告分区标题映射成颜色类；红色只给警告。"""

    if "警告" in title:
        return "view-warning"
    if "限额" in title:
        return "view-limits"
    if "增值" in title:
        return "view-allocations"
    if "证券" in title:
        return "view-securities"
    if "默认值" in title:
        return "view-muted"
    return "view-report"


def _snapshot(config_path: Path) -> dict[str, int]:
    """记录 config、budget 和所有 .bean 的 mtime，用于热更新。"""

    paths: set[Path] = set()
    try:
        config = load_config(config_path)
    except InputError:
        return {}
    paths.update({config.path, config.budgets, config.ledger})
    if config.ledger.parent.is_dir():
        paths.update(config.ledger.parent.rglob("*.bean"))
    snapshot: dict[str, int] = {}
    for path in paths:
        try:
            snapshot[str(path)] = os.stat(path).st_mtime_ns
        except OSError:
            continue
    return snapshot


def run_tui(config_path: Path, month: str | None = None) -> None:
    # 不启用终端鼠标上报：否则鼠标拖动会被 Textual 当作鼠标事件吃掉，
    # VS Code 等终端无法选择文本，Cmd+C 只会提示没有选区。
    BudgetTui(config_path, month).run(mouse=False)
