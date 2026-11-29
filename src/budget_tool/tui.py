"""只读终端界面：月报、待审、账本热更新。"""

from __future__ import annotations

import os
from dataclasses import dataclass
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


@dataclass
class ViewState:
    month: str
    report: str
    pending: str
    status: str


class BudgetTui(App):
    """只读总览；不编辑账本，不写文件。"""

    TITLE = "Beancount 预算"
    CSS = """
    Screen { layout: vertical; }
    #body { height: 1fr; }
    #report-pane { width: 2fr; border: solid $accent; }
    #pending-pane { width: 1fr; border: solid $warning; }
    #report, #pending { padding: 1 2; width: 100%; }
    """
    BINDINGS = [
        ("q", "quit", "退出"),
        ("r", "reload", "重算"),
        ("left", "prev_month", "上月"),
        ("right", "next_month", "下月"),
    ]

    def __init__(self, config_path: Path, month: str | None = None) -> None:
        super().__init__()
        self.config_path = Path(config_path)
        self.month = month or current_month()
        self._snapshot: dict[str, int] = {}

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="body"):
            with VerticalScroll(id="report-pane"):
                yield Static("载入中…", id="report", markup=False)
            with VerticalScroll(id="pending-pane"):
                yield Static("载入中…", id="pending", markup=False)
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
            analysis = compute(self.config_path, self.month)
        except InputError as error:
            self.sub_title = f"{self.month} · 配置错误"
            self.query_one("#report", Static).update(f"配置错误：{error}")
            self.query_one("#pending", Static).update("修好 config.yml 后自动重算。")
            return
        except Exception as error:  # 不让一次坏账本杀掉整个 TUI
            self.sub_title = f"{self.month} · 计算失败"
            self.query_one("#report", Static).update(f"计算失败：{error}")
            self.query_one("#pending", Static).update("修好账本后自动重算。")
            return

        self.sub_title = f"{self.month} · {'已认证' if analysis.status == 'certified' else '待审'}"
        self.query_one("#report", Static).update(render(analysis))
        if analysis.status == "pending":
            self.query_one("#pending", Static).update(pending_text(analysis))
        else:
            self.query_one("#pending", Static).update(certified_text(analysis))

    def action_reload(self) -> None:
        self._snapshot = _snapshot(self.config_path)
        self.refresh_view()

    def action_prev_month(self) -> None:
        self.month = month_shift(self.month, -1)
        self.refresh_view()

    def action_next_month(self) -> None:
        self.month = month_shift(self.month, 1)
        self.refresh_view()


def run_tui(config_path: Path, month: str | None = None) -> None:
    BudgetTui(config_path, month).run()
