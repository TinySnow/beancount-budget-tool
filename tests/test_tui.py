"""TUI 和待审文本的纯逻辑测试。"""

from datetime import date
from pathlib import Path
from types import SimpleNamespace

from budget_tool.audit import certified_text, pending_text
from budget_tool.model import Issue, PeriodRule, Plan, Source
from budget_tool.tui import month_shift, salary_cycle_start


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


def test_salary_cycle_start_uses_date_key_in_month() -> None:
    plan = Plan(
        path=Path("budget.yml"),
        purposes=(),
        rules=(
            PeriodRule("2025-10-10", date(2025, 10, 10), False, {}, {}),
            PeriodRule("2025-11-07", date(2025, 11, 7), False, {}, {}),
            PeriodRule("2025-12-05", date(2025, 12, 5), False, {}, {}),
        ),
    )

    assert salary_cycle_start(plan, "2025-11") == date(2025, 11, 7)
    assert salary_cycle_start(plan, "2025-09") is None


def test_tui_report_sections_switch(tmp_path: Path) -> None:
    import asyncio
    import textwrap

    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Bank CNY
            2026-01-01 open Equity:Init CNY

            2026-02-28 * "期初"
              Assets:Bank 1000 CNY
              Equity:Init -1000 CNY
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(
        """\
ledger:
  path: main.bean
  cutover: '2026-03-01'
  opening:
    Assets:Bank:
      CNY:
        生活费: '1000'
budgets: budget.yml
defaults:
  income_purpose: 自由资金
  expense_purpose: 生活费
  expense_category: 生活开销
  income_category: 自由资金
cycle:
  mode: month
report:
  currency: CNY
""",
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text("periods:\n  '2026-03': {}\n", encoding="utf-8")

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(tmp_path / "config.yml", "2026-03")
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._sections
            assert app._sections[0][0] == "总览"
            visible = [binding for binding in app.BINDINGS if binding.show]
            assert any(
                binding.key_display == "←/→"
                and binding.description == "切换分区"
                for binding in visible
            )
            assert any(
                binding.key_display == "[/]"
                and binding.description == "切换月份"
                for binding in visible
            )
            assert not any(binding.key in {"up", "down", "left", "["} for binding in visible)
            await pilot.press("right")
            assert app._section_index == 1
            await pilot.press("left")
            assert app._section_index == 0
            await pilot.press("]")
            assert app.month == "2026-04"
            await pilot.press("[")
            assert app.month == "2026-03"

            # 从待审界面查询流水，Esc 后回到待审。
            app._show_pending = True
            app._update_view()
            await pilot.press("f")
            app.query_one("#flow-input").value = "生活费"
            await pilot.press("enter")
            await pilot.pause()
            assert app._show_query
            assert "流水：生活费" in app._query_text
            await pilot.press("escape")
            assert not app._show_query
            assert app._show_pending

    asyncio.run(scenario())
