"""只读终端界面：月报、待审、账本热更新。"""

from __future__ import annotations

import os
from calendar import monthrange
from datetime import date
from pathlib import Path

from textual.app import App, ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.binding import Binding
from textual.widgets import Footer, Header, Input, Static

from .audit import certified_text, pending_text
from .config import load_config
from .engine import compute
from .errors import InputError
from .periods import cap_at, cycle_at
from .plan import load_plan
from .report import render, report_sections


def month_shift(month: str, delta: int) -> str:
    """按自然月前后移动；保留 YYYY-MM 格式。"""

    year, month_number = (int(part) for part in month.split("-", 1))
    total = year * 12 + (month_number - 1) + delta
    new_year, new_month = divmod(total, 12)
    return f"{new_year:04d}-{new_month + 1:02d}"


def current_month() -> str:
    today = date.today()
    return f"{today:%Y-%m}"


def salary_cycle_start(plan, month: str) -> date | None:
    """返回某自然月内的工资周期起点；没有日期键时返回 None。"""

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


class BudgetTui(App):
    """只读总览；不编辑账本，不写文件。"""

    TITLE = "Beancount 预算"
    CSS = """
    Screen { layout: vertical; }
    #main-pane { height: 1fr; border: solid $accent; }
    #body { padding: 1 2; width: 100%; }
    #flow-input { display: none; }
    """
    BINDINGS = [
        Binding("q", "quit", "退出"),
        Binding("r", "reload", "重算"),
        Binding("p", "toggle_pending", "报告/待审"),
        Binding("f", "query_flow", "查流水"),
        Binding("escape", "close_query", "关闭查询", show=False),
        Binding("left", "prev_section", "", show=False),
        Binding(
            "right", "next_section", "切换分区", key_display="←/→"
        ),
        Binding("[", "prev_month", "", show=False),
        Binding(
            "]", "next_month", "切换月份", key_display="[/]"
        ),
        Binding("c", "toggle_cycle", "自然月/工资周期"),
    ]

    def __init__(self, config_path: Path, month: str | None = None) -> None:
        super().__init__()
        self.config_path = Path(config_path)
        self.month = month or current_month()
        self._snapshot: dict[str, int] = {}
        self._show_pending = False
        self._salary_cycle = False
        self._status = ""
        self._report = "载入中…"
        self._pending = "载入中…"
        self._sections: tuple[tuple[str, str], ...] = ()
        self._section_index = 0
        self._show_query = False
        self._query_text = ""
        self._query_subject = ""
        self._query_start: date | None = None
        self._query_end: date | None = None
        self._query_return_pending = False

    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="main-pane"):
            yield Static("载入中…", id="body", markup=False)
        yield Input(placeholder="预算科目，例如 生活费；回车查询，Esc 返回", id="flow-input")
        yield Footer()

    def on_mount(self) -> None:
        self._snapshot = _snapshot(self.config_path)
        self.refresh_view()
        self.set_interval(1.0, self._poll)

    def _poll(self) -> None:
        current = _snapshot(self.config_path)
        if current != self._snapshot:
            self._snapshot = current
            self.refresh_view()

    def refresh_view(self) -> None:
        cycle_start = None
        if self._salary_cycle:
            try:
                config = load_config(self.config_path)
                plan = load_plan(config.budgets)
                self._plan = plan
                cycle_start = salary_cycle_start(plan, self.month)
            except InputError as error:
                self._report = f"配置错误：{error}"
                self._pending = "修好 config.yml 后自动重算。"
                self._status = "配置错误"
                self._update_view()
                return
            if cycle_start is None:
                self._report = (
                    f"{self.month} 没有工资周期键。\n\n"
                    "在 budget.yml 里为这个月写一个 `YYYY-MM-DD` 周期键。"
                )
                self._pending = "没有可显示的工资周期。"
                self._status = "无周期"
                self._update_view()
                return
            cap = cycle_at(self._plan, cycle_start)
            if cap is None or cap.end is None:
                self._report = (
                    f"{cycle_start:%Y-%m-%d} 开始的工资周期没有结束日期。\n\n"
                    "在 budget.yml 里补下一个 `YYYY-MM-DD` 周期键，才能确定本周期截止日。"
                )
                self._pending = "缺少下一个工资周期键。"
                self._status = "周期未完成"
                self._update_view()
                return
        try:
            analysis = compute(
                self.config_path,
                None if self._salary_cycle else self.month,
                cycle_start.isoformat() if cycle_start is not None else None,
                collect_all=True,
            )
        except InputError as error:
            self.sub_title = f"{self.month} · 配置错误"
            self._report = f"配置错误：{error}"
            self._pending = "修好 config.yml 后自动重算。"
            self._update_view()
            return
        except Exception as error:  # 不让一次坏账本杀掉整个 TUI
            self.sub_title = f"{self.month} · 计算失败"
            self._report = f"计算失败：{error}"
            self._pending = "修好账本后自动重算。"
            self._update_view()
            return

        status = "已认证" if analysis.status == "certified" else "待审"
        self._query_start = analysis.period_start
        self._query_end = analysis.as_of
        self.sub_title = f"{self.month} · {status}"
        self._report = render(analysis)
        old_section = (
            self._sections[self._section_index][0]
            if self._sections and self._section_index < len(self._sections)
            else None
        )
        if analysis.status == "certified":
            self._sections = report_sections(analysis)
        else:
            self._sections = ()
        titles = [title for title, _text in self._sections]
        self._section_index = (
            titles.index(old_section)
            if old_section in titles
            else 0
        )
        self._pending = (
            pending_text(analysis)
            if analysis.status == "pending"
            else certified_text(analysis)
        )
        if status != self._status:
            self._show_pending = analysis.status == "pending"
        self._status = status
        self._update_view()

    def _update_view(self) -> None:
        section_title = ""
        if self._show_query:
            text = self._query_text
            view = f"流水 · {self._query_subject}"
        elif self._show_pending:
            text = self._pending
            view = "待审"
        elif self._sections:
            section_title, text = self._sections[self._section_index]
            view = f"报告 · {section_title}"
        else:
            text = self._report
            view = "报告"
        self.query_one("#body", Static).update(text)
        mode = "工资周期" if self._salary_cycle else "自然月"
        self.sub_title = f"{self.month} · {mode} · {self._status or '载入中'} · {view}"

    def action_query_flow(self) -> None:
        self._query_return_pending = self._show_pending
        input_widget = self.query_one("#flow-input", Input)
        input_widget.display = True
        input_widget.focus()

    def _run_query(self, text: str) -> None:
        subject = text.strip()
        if not subject:
            self.action_close_query()
            return
        if self._query_start is None or self._query_end is None:
            return
        from .query import QueryFlowResult, query_flow, render_flow_text

        try:
            result = query_flow(
                self.config_path,
                self._query_start.isoformat(),
                self._query_end.isoformat(),
                subject=subject,
            )
        except InputError as error:
            self._query_text = f"查询失败：{error}"
        else:
            if isinstance(result, QueryFlowResult):
                pending = (
                    result.analysis is not None
                    and result.analysis.status == "pending"
                )
                self._query_text = render_flow_text(result, diagnostic=pending)
            else:
                self._query_text = "查询失败：没有可用结果"
        self._show_query = True
        self._query_subject = subject
        self.query_one("#flow-input", Input).display = False
        self.query_one("#main-pane").focus()
        self._update_view()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "flow-input":
            return
        self._run_query(event.value)

    def action_close_query(self, keep_text: bool = False) -> None:
        input_widget = self.query_one("#flow-input", Input)
        input_widget.display = False
        if not keep_text:
            input_widget.value = ""
        self._show_query = False
        self._show_pending = self._query_return_pending
        self.query_one("#main-pane").focus()
        self._update_view()

    def action_reload(self) -> None:
        self._snapshot = _snapshot(self.config_path)
        self.refresh_view()

    def action_toggle_pending(self) -> None:
        self._show_query = False
        self._show_pending = not self._show_pending
        self._update_view()

    def action_next_section(self) -> None:
        if self._sections and not self._show_pending:
            self._section_index = (self._section_index + 1) % len(self._sections)
            self._update_view()

    def action_prev_section(self) -> None:
        if self._sections and not self._show_pending:
            self._section_index = (self._section_index - 1) % len(self._sections)
            self._update_view()

    def action_toggle_cycle(self) -> None:
        self._salary_cycle = not self._salary_cycle
        self.refresh_view()

    def action_prev_month(self) -> None:
        self.month = month_shift(self.month, -1)
        self.refresh_view()

    def action_next_month(self) -> None:
        self.month = month_shift(self.month, 1)
        self.refresh_view()


def run_tui(config_path: Path, month: str | None = None) -> None:
    BudgetTui(config_path, month).run()
