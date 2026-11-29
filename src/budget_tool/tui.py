"""只读终端界面：月报、待审、账本热更新。"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from textual.app import App, ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Footer, Header, Static

from .audit import certified_text, pending_text
from .config import load_config
from .engine import compute
from .errors import InputError
from .report import render


def month_shift(month: str, delta: int) -> str:
    """按自然月前后移动；保留 YYYY-MM 格式。"""

    year, month_number = (int(part) for part in month.split("-", 1))
    total = year * 12 + (month_number - 1) + delta
    new_year, new_month = divmod(total, 12)
    return f"{new_year:04d}-{new_month + 1:02d}"


def current_month() -> str:
    today = date.today()
    return f"{today:%Y-%m}"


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
    """
    BINDINGS = [
        ("q", "quit", "退出"),
        ("r", "reload", "重算"),
        ("p", "toggle_pending", "报告/待审"),
        ("left", "prev_month", "上月"),
        ("right", "next_month", "下月"),
    ]

    def __init__(self, config_path: Path, month: str | None = None) -> None:
        super().__init__()
        self.config_path = Path(config_path)
        self.month = month or current_month()
        self._snapshot: dict[str, int] = {}
        self._show_pending = False
        self._status = ""
        self._report = "载入中…"
        self._pending = "载入中…"

    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="main-pane"):
            yield Static("载入中…", id="body", markup=False)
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
        try:
            analysis = compute(self.config_path, self.month, collect_all=True)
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
        self.sub_title = f"{self.month} · {status}"
        self._report = render(analysis)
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
        text = self._pending if self._show_pending else self._report
        self.query_one("#body", Static).update(text)
        view = "待审" if self._show_pending else "报告"
        self.sub_title = f"{self.month} · {self._status or '载入中'} · {view}"

    def action_reload(self) -> None:
        self._snapshot = _snapshot(self.config_path)
        self.refresh_view()

    def action_toggle_pending(self) -> None:
        self._show_pending = not self._show_pending
        self._update_view()

    def action_prev_month(self) -> None:
        self.month = month_shift(self.month, -1)
        self.refresh_view()

    def action_next_month(self) -> None:
        self.month = month_shift(self.month, 1)
        self.refresh_view()


def run_tui(config_path: Path, month: str | None = None) -> None:
    BudgetTui(config_path, month).run()
