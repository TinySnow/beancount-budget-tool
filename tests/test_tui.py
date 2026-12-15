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

    assert "2025-12-01 待审清单（1 条）" in text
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
                and binding.description == "切换周期"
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
            assert "回车确认" in app._hints_text
            assert app._input_mode == "flow_subject"
            await pilot.press("enter")
            assert app._input_mode == "flow_account"
            assert "0 = 不指定" in app.query_one("#body").render().plain
            await pilot.press("enter")
            await pilot.pause()
            assert app._show_query
            assert "流水：生活费" in app._query_text
            await pilot.press("escape")
            assert not app._show_query
            assert app._show_pending

    asyncio.run(scenario())


def test_parse_jump_accepts_month_and_exact_date() -> None:
    from budget_tool.tui import parse_jump

    assert parse_jump("2026-04") == ("2026-04", None)
    assert parse_jump("2026-04-19")[0] == "2026-04"
    assert parse_jump("2026-04-19")[1] == date(2026, 4, 19)
    try:
        parse_jump("2026/04")
    except Exception as error:  # noqa: BLE001 - 这里只验证会报错
        assert "YYYY-MM" in str(error) or "无法识别" in str(error)
    else:
        raise AssertionError("非法日期应当报错")


def test_cycle_start_for_date_uses_prior_key() -> None:
    from budget_tool.tui import cycle_start_for_date

    plan = Plan(
        path=Path("budget.yml"),
        purposes=(),
        rules=(
            PeriodRule("2026-03-07", date(2026, 3, 7), False, {}, {}),
            PeriodRule("2026-04-19", date(2026, 4, 19), False, {}, {}),
        ),
    )

    assert cycle_start_for_date(plan, date(2026, 3, 7)) == date(2026, 3, 7)
    assert cycle_start_for_date(plan, date(2026, 4, 18)) == date(2026, 3, 7)
    assert cycle_start_for_date(plan, date(2026, 4, 19)) == date(2026, 4, 19)
    assert cycle_start_for_date(plan, date(2026, 2, 1)) is None


def test_pending_page_filters_groups_and_shows_detail() -> None:
    from budget_tool.tui import pending_page_text

    issues = (
        Issue(
            code="FUND_SOURCE_AMBIGUOUS",
            at=Source("/tmp/main.bean", 10),
            problem="资产腿没有写 fund",
            evidence="/tmp/main.bean:10",
            fix="补 fund: \"生活费\"",
            after="补上后待审消失",
        ),
        Issue(
            code="VOLUNTARY_NEGATIVE",
            at=Source("/tmp/main.bean", 20),
            problem="转账后余额为负",
            evidence="/tmp/main.bean:20",
            fix="先补足来源用途",
            after="补足后待审消失",
        ),
    )
    analysis = SimpleNamespace(
        period_start=date(2026, 10, 1),
        as_of=date(2026, 10, 20),
        issues=issues,
    )

    page = pending_page_text(analysis, index=1)
    assert "【修复计划】" in page
    assert "缺用途标签/期初缺失 · 1 条" in page
    assert "> " in page
    filtered = pending_page_text(analysis, group="slice")
    assert "FUND_SOURCE_AMBIGUOUS" not in filtered
    assert "VOLUNTARY_NEGATIVE" in filtered
    detail = pending_page_text(analysis, group="slice", detail=True)
    for label in ("问题：", "证据：", "怎么改：", "改完预期："):
        assert label in detail


def test_tui_three_states_and_export(tmp_path: Path) -> None:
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
        textwrap.dedent(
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
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text(
        "periods:\n  '2026-03': {}\n  '2026-04': {}\n", encoding="utf-8"
    )

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(tmp_path / "config.yml", "2026-03")
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._status == "已认证"
            # 配置状态：s 进入，再按 s 返回。
            await pilot.press("s")
            assert app._show_config
            assert "配置状态" in app._config_text
            await pilot.press("s")
            assert not app._show_config
            # 分区颜色：警告分区必须是红色类，配置/待审各自有类。
            titles = [title for title, _text in app._sections]
            app._section_index = titles.index("警告")
            app._update_view()
            assert "view-warning" in app.query_one("#body").classes
            await pilot.press("s")
            assert "view-config" in app.query_one("#body").classes
            await pilot.press("s")
            # 日期跳转：g 输入 YYYY-MM。
            await pilot.press("g")
            app.query_one("#action-input").value = "2026-04"
            await pilot.press("enter")
            await pilot.pause()
            assert app.month == "2026-04"
            # 导出：e 输入路径，写入和命令行同一实现。
            target = tmp_path / "report.json"
            await pilot.press("e")
            app.query_one("#action-input").value = str(target)
            await pilot.press("enter")
            await pilot.pause()
            assert target.is_file()
            assert "已导出" in app._last_message
            assert target.read_text(encoding="utf-8").lstrip().startswith("{")

    asyncio.run(scenario())


def test_tui_salary_cycle_can_move_both_directions(tmp_path: Path) -> None:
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
        textwrap.dedent(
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
              mode: salary
            report:
              currency: CNY
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text(
        textwrap.dedent(
            """\
            periods:
              '2026-03-07':
                expense_targets:
                  生活开销: '1000'
              '2026-04-19':
                expense_targets:
                  生活开销: '1000'
            """
        ),
        encoding="utf-8",
    )

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(tmp_path / "config.yml", "2026-03")
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("c")
            assert app._salary_cycle
            assert app._status == "已认证"
            assert app._reference_date == date(2026, 3, 31)
            await pilot.press("]")
            assert app.month == "2026-04"
            assert app._reference_date == date(2026, 4, 19)
            await pilot.press("[")
            assert app.month == "2026-03"
            assert app._reference_date == date(2026, 3, 7)

    asyncio.run(scenario())


def test_help_page_lists_every_binding() -> None:
    from budget_tool.tui import BudgetTui, _binding_display, render_help_text

    text = render_help_text(BudgetTui.BINDINGS, "2026-10 · 自然月 · 已认证 · 报告")
    assert "按键帮助" in text
    for binding in BudgetTui.BINDINGS:
        assert binding.description.strip(), f"按键 {binding.key} 缺少说明"
        assert _binding_display(binding) in text
        assert binding.description in text
    assert "输入框：回车确认" in text


def test_tui_every_screen_has_hints(tmp_path: Path) -> None:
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
        textwrap.dedent(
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
              expense_category: 生活开销
            cycle:
              mode: month
            report:
              currency: CNY
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text(
        "periods:\n  '2026-03': {}\n", encoding="utf-8"
    )

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(tmp_path / "config.yml", "2026-03")
        async with app.run_test() as pilot:
            await pilot.pause()
            assert "←/→" in app._hints_text
            assert "h 全部按键" in app._hints_text
            # 配置页提示怎么退出。
            await pilot.press("s")
            assert "关闭配置" in app._hints_text
            # h 打开帮助，Esc 返回。
            await pilot.press("h")
            assert app._show_help
            assert "按键帮助" in app.query_one("#body").render().plain
            assert "Esc 或 h 返回" in app._hints_text
            await pilot.press("escape")
            assert not app._show_help
            # 查流水结果页提示正倒序切换键。
            await pilot.press("f")
            assert "回车确认" in app._hints_text
            await pilot.press("enter")
            await pilot.press("enter")
            await pilot.pause()
            assert app._show_query
            assert "o 切换正序/倒序" in app._hints_text
            await pilot.press("o")
            await pilot.pause()
            assert app._query_order == "asc"
            assert "正序" in app.sub_title
            assert "正序" in app._hints_text
            await pilot.press("o")
            assert app._query_order == "desc"

    asyncio.run(scenario())


def test_tui_pending_screen_hints_and_detail(tmp_path: Path) -> None:
    import asyncio
    import textwrap

    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Bank CNY
            2026-01-01 open Expenses:Food CNY
            2026-01-01 open Equity:Init CNY

            2026-02-28 * "期初"
              Assets:Bank 1000 CNY
              Equity:Init -1000 CNY

            2026-03-10 * "午饭"
              budget: "生活开销"
              Expenses:Food 10 CNY
              Assets:Bank -10 CNY
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(
        textwrap.dedent(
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
              expense_purpose: 生活费
              expense_category: 生活开销
            cycle:
              mode: month
            report:
              currency: CNY
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text(
        "periods:\n  '2026-03': {}\n", encoding="utf-8"
    )

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(tmp_path / "config.yml", "2026-03")
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._status == "待审"
            assert app._show_pending
            assert "Enter 完整建议" in app._hints_text
            assert "t 筛选根因" in app._hints_text
            assert "待审（1/1）" in app.sub_title
            await pilot.press("enter")
            assert "Enter 收起完整建议" in app._hints_text
            assert "待审 · 完整建议" in app.sub_title
            await pilot.press("enter")
            assert "Enter 完整建议" in app._hints_text

    asyncio.run(scenario())


def test_run_tui_disables_mouse_capture_for_terminal_selection(monkeypatch, tmp_path) -> None:
    """TUI 必须让终端自己处理拖选，否则 VS Code 的 Cmd+C 永远没有选区。"""

    from budget_tool import tui

    calls = {}

    class FakeApp:
        def __init__(self, config_path, month=None) -> None:
            calls["init"] = (config_path, month)

        def run(self, **kwargs) -> None:
            calls["run"] = kwargs

    monkeypatch.setattr(tui, "BudgetTui", FakeApp)
    config = tmp_path / "config.yml"
    tui.run_tui(config, "2026-03")
    assert calls["init"] == (config, "2026-03")
    assert calls["run"] == {"mouse": False}
