"""TUI 查流水的两步编号选择：预算科目 -> 会计科目（0 = 不指定）。"""

import textwrap
from pathlib import Path

CONFIG = """\
ledger:
  path: main.bean
  cutover: '2026-03-01'
  opening:
    Assets:Wallet:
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

LEDGER = """\
option "operating_currency" "CNY"
2026-02-01 open Assets:Wallet CNY
2026-02-01 open Assets:Bank CNY
2026-02-01 open Expenses:Travel CNY
2026-02-01 open Income:Salary CNY
2026-02-01 open Equity:Init CNY

2026-02-28 * "期初"
  Assets:Wallet 1000 CNY
  Equity:Init -1000 CNY

2026-03-05 * "工资"
  Assets:Wallet 500 CNY
    fund: "旅游"
  Income:Salary -500 CNY
    budget: "自由资金"

2026-03-06 * "存银行"
  Assets:Bank 200 CNY
    fund: "旅游"
  Assets:Wallet -200 CNY
    fund: "旅游"
"""


def _write_case(tmp_path: Path) -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(LEDGER), encoding="utf-8")
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text("periods:\n  '2026-03': {}\n", encoding="utf-8")
    return tmp_path / "config.yml"


def _option_number(app, value):
    return next(option.number for option in app._pick_options if option.value == value)


def test_flow_picker_lists_subject_then_account_with_zero_default(tmp_path: Path) -> None:
    import asyncio

    config = _write_case(tmp_path)

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(config, "2026-03")
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("f")
            await pilot.pause()
            assert app._input_mode == "flow_subject"
            subjects = {option.value for option in app._pick_options}
            assert {"旅游", "生活费"} <= subjects
            assert "查流水 · 预算科目" in app.query_one("#body").render().plain
            assert "回车确认" in app._hints_text
            assert "Esc 取消" in app._hints_text

            await pilot.press("enter")
            # 默认高亮第一项，进入会计科目步骤。
            assert app._input_mode == "flow_account"
            body = app.query_one("#body").render().plain
            assert "0 = 不指定" in body
            assert app._pick_options[0].value is None
            assert app._pick_cursor == 0

            # 空回车选中高亮项 0：不指定会计科目，保留全量流水。
            await pilot.press("enter")
            await pilot.pause()
            assert app._show_query
            assert app._query_account is None
            assert "会计科目：不指定（全部）" in app._query_text
            assert "流水：旅游" in app._query_text
            assert "Assets:Bank" in app._query_text
            assert "Assets:Wallet" in app._query_text
            assert "a 切换会计科目" in app._hints_text

    asyncio.run(scenario())


def test_flow_picker_account_filter_and_back_to_all(tmp_path: Path) -> None:
    import asyncio

    config = _write_case(tmp_path)

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(config, "2026-03")
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("f")
            await pilot.pause()
            subject_number = _option_number(app, "旅游")
            app.query_one("#action-input").value = str(subject_number)
            await pilot.press("enter")
            assert app._input_mode == "flow_account"
            bank_number = _option_number(app, "Assets:Bank")
            app.query_one("#action-input").value = str(bank_number)
            await pilot.press("enter")
            await pilot.pause()
            assert app._query_account == "Assets:Bank"
            assert "会计科目：Assets:Bank" in app._query_text
            assert "Assets:Bank" in app._query_text
            assert "Assets:Wallet" not in app._query_text

            # 在结果页按 a 重新选择；0 回到该预算科目的全量账户。
            await pilot.press("a")
            await pilot.pause()
            assert app._input_mode == "flow_account"
            assert app._pick_options[app._pick_cursor].value == "Assets:Bank"
            app.query_one("#action-input").value = "0"
            await pilot.press("enter")
            await pilot.pause()
            assert app._query_account is None
            assert "会计科目：不指定（全部）" in app._query_text
            assert "Assets:Bank" in app._query_text
            assert "Assets:Wallet" in app._query_text

    asyncio.run(scenario())


def test_flow_picker_escape_arrows_invalid_number_and_stale_snapshot(tmp_path: Path) -> None:
    import asyncio

    config = _write_case(tmp_path)

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(config, "2026-03")
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            await pilot.press("f")
            await pilot.pause()
            # ↑/↓ 可以在长列表里移动高亮项。
            first_subject = app._pick_options[app._pick_cursor].value
            await pilot.press("down")
            assert app._pick_options[app._pick_cursor].value != first_subject

            # 非法编号不清空界面，也不静默当成 0。
            app.query_one("#action-input").value = "999"
            await pilot.press("enter")
            assert app._input_mode == "flow_subject"
            assert app.query_one("#action-input").display
            assert "请输入编号或名称" in app._last_message

            # 第二步 Esc 回到第一步；再 Esc 退出选择器。
            app.query_one("#action-input").value = ""
            await pilot.press("enter")
            assert app._input_mode == "flow_account"
            await pilot.press("escape")
            assert app._input_mode == "flow_subject"
            await pilot.press("escape")
            assert app._input_mode is None
            assert not app._show_query

            # 选择期间账本变化：提交时必须拒绝旧编号，不能静默查错对象。
            await pilot.press("f")
            await pilot.pause()
            app._snapshot = {**app._snapshot, "changed-during-picker": 1}
            await pilot.press("enter")
            assert app._input_mode is None
            assert app._last_message == "账本已变化，请重新按 f 查流水"
            assert not app._show_query

    asyncio.run(scenario())


def test_y_copies_full_plain_flow_text_not_just_viewport(tmp_path, monkeypatch) -> None:
    """y 复制整份流水文本，不依赖拖动选区，也不包含 TUI 边框。"""

    import asyncio
    from types import SimpleNamespace

    from budget_tool import tui

    config = _write_case(tmp_path)
    copied: list[str] = []

    def fake_run(args, **kwargs):
        assert args == ["pbcopy"]
        copied.append(kwargs["input"])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(tui.sys, "platform", "darwin")
    monkeypatch.setattr(tui.subprocess, "run", fake_run)

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(config, "2026-03")
        async with app.run_test(size=(78, 12)) as pilot:
            await pilot.pause()
            await pilot.press("f")
            subject_number = next(o.number for o in app._pick_options if o.value == "旅游")
            app.query_one("#action-input").value = str(subject_number)
            await pilot.press("enter")
            app.query_one("#action-input").value = "0"
            await pilot.press("enter")
            await pilot.pause()
            full_query = app._query_text
            assert app._show_query
            assert len(full_query.splitlines()) > 8  # 比可视区域长，不能靠拖选整份复制

            await pilot.press("y")
            await pilot.pause()
            assert copied == [full_query]
            assert "预算科目：旅游" in copied[0]
            assert "【期初】" in copied[0]
            assert "y 复制整份流水" in app._hints_text
            assert "已复制当前内容" in app._last_message
            # 边框是 TUI 绘制的字符，正式复制文本里不应出现。
            for border in ("╭", "╮", "│", "─"):
                assert border not in copied[0]

    asyncio.run(scenario())


def test_tui_flow_renderer_uses_wide_aligned_table(tmp_path: Path) -> None:
    from budget_tool.query import query_flow, render_flow_text
    from budget_tool.report import _width

    config = _write_case(tmp_path)
    result = query_flow(config, "2026-03", "2026-03", subject="旅游")
    text = render_flow_text(result, max_width=42)
    lines = text.splitlines()

    # 章节顺序正确；TUI 流水不再折行，也不使用卡片标签。
    assert lines.index("【期初】") < lines.index("【逐笔变动】") < lines.index("【期末】")
    assert any(_width(line) > 42 for line in lines)
    assert "  日期：" not in text
    assert "  摘要：" not in text

    header_index = lines.index("【逐笔变动】") + 1
    header = lines[header_index]
    data = lines[header_index + 1]
    assert header.lstrip().startswith("日期")
    assert "账户" in header and "摘要" in header and "来源" in header
    # 一行就是一条完整流水：日期、账户和来源都在同一行，交给横向滚动。
    assert data.startswith("  2026-03-06")
    assert "Assets:Bank" in data and "存银行" in data and "main.bean:" in data
    # 表格每行宽度一致；表头在各自列内填充到同一宽度。
    assert _width(header) == _width(data)


def test_tui_flow_view_scrolls_horizontally_with_arrows(tmp_path: Path) -> None:
    import asyncio

    config = _write_case(tmp_path)

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(config, "2026-03")
        async with app.run_test(size=(80, 30)) as pilot:
            await pilot.pause()
            await pilot.press("f")
            subject_number = next(o.number for o in app._pick_options if o.value == "旅游")
            app.query_one("#action-input").value = str(subject_number)
            await pilot.press("enter")
            app.query_one("#action-input").value = "0"
            await pilot.press("enter")
            await pilot.pause()
            main = app.query_one("#main-pane")
            body = app.query_one("#body")
            assert app._show_query
            assert "view-scroll-x" in body.classes
            assert main.max_scroll_x > 0
            assert main.scroll_x == 0

            await pilot.press("right")
            await pilot.pause()
            assert main.scroll_x == 8
            await pilot.press("left")
            await pilot.pause()
            assert main.scroll_x == 0

            # 退出流水后左右键恢复为报告分区切换。
            await pilot.press("escape")
            await pilot.pause()
            assert not app._show_query
            before = app._section_index
            await pilot.press("right")
            await pilot.pause()
            assert app._section_index != before

    asyncio.run(scenario())


def test_tui_report_view_scrolls_horizontally_with_shift_arrows(tmp_path: Path) -> None:
    import asyncio

    config = _write_case(tmp_path)

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(config, "2026-03")
        async with app.run_test(size=(80, 30)) as pilot:
            await pilot.pause()
            titles = [title for title, _text in app._sections]
            app._section_index = titles.index("本期流量")
            app._update_view()
            await pilot.pause()
            main = app.query_one("#main-pane")
            body = app.query_one("#body")
            assert "view-scroll-x" in body.classes
            assert main.max_scroll_x > 0
            assert main.scroll_x == 0
            await pilot.press("shift+right")
            await pilot.pause()
            assert main.scroll_x == 8
            await pilot.press("shift+left")
            await pilot.pause()
            assert main.scroll_x == 0

    asyncio.run(scenario())


def test_report_sections_order_reverses_table_rows_only(tmp_path: Path) -> None:
    from budget_tool.engine import compute
    from budget_tool.report import report_sections

    analysis = compute(_write_case(tmp_path), "2026-03")
    asc = dict(report_sections(analysis))
    desc = dict(report_sections(analysis, order="desc"))
    asc_lines = asc["账户用途分布"].splitlines()
    desc_lines = desc["账户用途分布"].splitlines()
    assert asc_lines[:2] == desc_lines[:2]  # 标题、表头不参与倒序
    assert asc_lines[2:] == list(reversed(desc_lines[2:]))
    assert "本期流量" in asc and asc["本期流量"] == desc["本期流量"]  # 单行无需翻转


def test_tui_o_toggles_report_table_order(tmp_path: Path) -> None:
    import asyncio

    config = _write_case(tmp_path)

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(config, "2026-03")
        async with app.run_test(size=(80, 30)) as pilot:
            await pilot.pause()
            titles = [title for title, _text in app._sections]
            assert "o 正/倒序" in app._hints_text
            index = titles.index("账户用途分布")
            app._section_index = index
            app._update_view()
            asc_text = app._sections[index][1]
            await pilot.press("o")
            await pilot.pause()
            assert app._report_order == "desc"
            assert app._sections[index][1] != asc_text
            assert app._sections[index][1].splitlines()[2:] == list(
                reversed(asc_text.splitlines()[2:])
            )
            assert "报告列表已切换为倒序" in app._last_message
            await pilot.press("o")
            await pilot.pause()
            assert app._report_order == "asc"
            assert app._sections[index][1] == asc_text
            assert "报告列表已切换为正序" in app._last_message

    asyncio.run(scenario())
