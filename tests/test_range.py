"""区间报告：任意起止日期的总体用途、消费、收入、追踪专题。"""

import textwrap
from decimal import Decimal
from pathlib import Path

import pytest

from budget_tool import cli
from budget_tool.engine import compute
from budget_tool.errors import InputError
from budget_tool.report import render, report_sections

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

BUDGET = """\
periods:
  '2026-03':
    allocation_targets:
      旅游: '500'
  '2026-04-01':
    expense_targets:
      生活开销: '100'
"""

LEDGER = """\
option "operating_currency" "CNY"
2026-02-01 open Assets:Wallet CNY
2026-02-01 open Expenses:Travel CNY
2026-02-01 open Expenses:Food CNY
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

2026-04-10 * "旅游"
  Expenses:Travel 300 CNY
    budget: "生活开销"
    tracking: "旅行 300，大额支出"
  Assets:Wallet -300 CNY
    fund: "旅游"

2026-05-20 * "超市"
  Expenses:Food 100 CNY
    budget: "生活开销"
    tracking: "大额支出 50"
  Assets:Wallet -100 CNY
    fund: "生活费"
"""


def _write_case(tmp_path: Path) -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(LEDGER), encoding="utf-8")
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")
    return tmp_path / "config.yml"


def test_range_overview_aggregates_arbitrary_dates(tmp_path: Path) -> None:
    analysis = compute(
        _write_case(tmp_path), range_start="2026-03", range_end="2026-06"
    )

    assert analysis.status == "certified"
    assert analysis.mode == "range"
    assert analysis.period_start.isoformat() == "2026-03-01"
    assert analysis.period_end.isoformat() == "2026-06-30"
    # 区间报告不套月度/周期限额与增值目标，也不因此产生待审。
    assert analysis.cap is None
    assert analysis.limits == ()
    assert analysis.allocations == ()
    events = [
        event
        for event in analysis.events
        if analysis.period_start <= event.date <= analysis.as_of
    ]
    assert sum((e.amount for e in events if e.kind == "income"), Decimal("0")) == Decimal("500")
    assert sum((e.amount for e in events if e.kind == "expense"), Decimal("0")) == Decimal("400")
    assert {row.name: row.amount for row in analysis.tracking} == {
        "旅行": Decimal("300"),
        "大额支出": Decimal("350"),
    }
    movements = {row.subject: row for row in analysis.range_movements}
    assert movements["旅游"].opening == Decimal("0")
    assert movements["旅游"].closing == Decimal("200")
    assert movements["旅游"].net_allocation == Decimal("500")
    assert movements["生活费"].closing == Decimal("900")
    assert movements["生活费"].net_allocation == Decimal("0")


def test_range_starts_at_cutover_for_earlier_request(tmp_path: Path) -> None:
    analysis = compute(
        _write_case(tmp_path), range_start="2026-01", range_end="2026-03"
    )

    assert analysis.period_start.isoformat() == "2026-03-01"
    assert analysis.period_end.isoformat() == "2026-03-31"


def test_range_report_sections_have_no_period_limits(tmp_path: Path) -> None:
    analysis = compute(
        _write_case(tmp_path), range_start="2026-03", range_end="2026-06"
    )

    text = render(analysis)
    assert "区间报告" in text
    assert "【区间用途变动】" in text
    assert "【区间收入】" in text
    assert "【区间消费】" in text
    assert "【追踪专题】" in text
    assert "【限额目标】" not in text
    assert "【增值目标" not in text
    titles = [title for title, _text in report_sections(analysis)]
    assert "区间用途变动" in titles
    assert "限额目标" not in titles
    # 区间边界之外（5 月）的交易不能混入 3-4 月的区间报告。
    only_spring = compute(
        _write_case(tmp_path), range_start="2026-03", range_end="2026-04"
    )
    assert sum(
        (event.amount for event in only_spring.events if event.kind == "expense"),
        Decimal("0"),
    ) == Decimal("300")


def test_range_export_document_has_movements(tmp_path: Path) -> None:
    from budget_tool.export import report_document

    analysis = compute(
        _write_case(tmp_path), range_start="2026-03", range_end="2026-06"
    )
    document = report_document(analysis)
    assert document["mode"] == "range"
    assert document["limits"] == []
    assert document["allocations"] == []
    movements = {row["subject"]: row for row in document["range_movements"]}
    assert movements["旅游"]["opening"] == "0"
    assert movements["旅游"]["net_allocation"] == "500"
    assert movements["旅游"]["closing"] == "200"


def test_range_input_rules(tmp_path: Path) -> None:
    config = _write_case(tmp_path)
    with pytest.raises(InputError):
        compute(config, month="2026-03", range_start="2026-03", range_end="2026-04")
    with pytest.raises(InputError):
        compute(config, range_start="2026-03")
    with pytest.raises(InputError):
        compute(config, range_start="2026-05", range_end="2026-03")
    with pytest.raises(InputError):
        compute(config, range_start="2025-01", range_end="2026-02")


def test_cli_range_report_and_conflicting_args(tmp_path: Path, capsys) -> None:
    config = _write_case(tmp_path)

    code = cli.main(
        ["report", "--config", str(config), "--from", "2026-03", "--to", "2026-06"]
    )
    output = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "区间报告" in output
    assert "【区间用途变动】" in output

    bad = cli.main(
        [
            "report", "--config", str(config), "--month", "2026-03",
            "--from", "2026-03", "--to", "2026-06",
        ]
    )
    captured = capsys.readouterr()
    assert bad == cli.EXIT_INPUT
    assert "只能选一组" in captured.err


def test_tui_parse_range_input_variants() -> None:
    from budget_tool.tui import parse_range_input

    assert parse_range_input("2023-07 2026-12")[0].isoformat() == "2023-07-01"
    assert parse_range_input("2023-07 2026-12")[1].isoformat() == "2026-12-31"
    assert parse_range_input("2023-07~2026-12")[1].isoformat() == "2026-12-31"
    assert parse_range_input("23.7-26.12")[0].isoformat() == "2023-07-01"
    assert parse_range_input("23.7-26.12")[1].isoformat() == "2026-12-31"
    assert parse_range_input("2023-07-01 2026-12-15")[0].isoformat() == "2023-07-01"
    with pytest.raises(InputError):
        parse_range_input("not a range")


def test_tui_range_view_round_trip(tmp_path: Path) -> None:
    import asyncio

    config = _write_case(tmp_path)

    async def scenario() -> None:
        from budget_tool.tui import BudgetTui

        app = BudgetTui(config, "2026-03")
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("v")
            app.query_one("#action-input").value = "2026-03 2026-04"
            await pilot.press("enter")
            await pilot.pause()
            assert app._show_range
            assert app._analysis is not None
            assert app._analysis.mode == "range"
            assert app._analysis.period_end.isoformat() == "2026-04-30"
            assert "区间" in app.sub_title
            assert "区间用途变动" in [title for title, _text in app._sections]
            assert "重选区间" in app._hints_text
            await pilot.press("escape")
            assert not app._show_range
            assert app._analysis is not None
            assert app._analysis.mode == "month"
            assert "v 区间" in app._hints_text

    asyncio.run(scenario())
