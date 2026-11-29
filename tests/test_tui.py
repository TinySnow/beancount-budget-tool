"""TUI 和待审文本的纯逻辑测试。"""

from datetime import date
from types import SimpleNamespace

from budget_tool.audit import certified_text, pending_text
from budget_tool.model import Issue, Source
from budget_tool.tui import month_shift


def test_month_shift_crosses_year_boundary() -> None:
    assert month_shift("2025-01", -1) == "2024-12"
    assert month_shift("2025-12", 1) == "2026-01"
    assert month_shift("2025-12", -2) == "2025-10"


def test_pending_text_has_file_line_and_fix() -> None:
    issue = Issue(
        code="VOLUNTARY_NEGATIVE",
        at=Source("/tmp/main.bean", 42),
        problem="买入后余额为负",
        evidence="2025-12-01",
        fix="补 fund 标签",
        after="重算",
    )
    analysis = SimpleNamespace(
        period_start=date(2025, 12, 1),
        issues=(issue,),
    )

    text = pending_text(analysis)

    assert "2025-12-01 待审（1 条）" in text
    assert "[VOLUNTARY_NEGATIVE]" in text
    assert "/tmp/main.bean:42" in text
    assert "补 fund 标签" in text
    assert certified_text(analysis).startswith("2025-12-01 已认证")
