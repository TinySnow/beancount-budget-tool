"""里程碑 3b-2：发薪周期报告与跨月 allocation 拆行。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.engine import compute
from config_util import new_config
from budget_tool.report import render

CONFIG = """\
ledger: main.bean
budgets: budget.yml
cutover: '2026-03-01'

defaults:
  income_purpose: 自由资金
  expense_purpose: 生活费
  expense_category: 生活开销

cycle:
  mode: month

report:
  currency: CNY

opening:
  Assets:Bank:Daily:
    CNY:
      自由资金: '1000'
      生活费: '1000'
  Assets:Bank:Savings:
    CNY:
      储蓄: '500'
"""

LEDGER = """\
option "operating_currency" "CNY"
2026-01-01 open Assets:Bank:Daily CNY
2026-01-01 open Assets:Bank:Savings CNY
2026-01-01 open Equity:Init CNY
2026-01-01 open Expenses:Consume:生活 CNY

2026-02-28 * "期初"
  Assets:Bank:Daily 1000 CNY
    fund: "自由资金"
  Assets:Bank:Daily 1000 CNY
    fund: "生活费"
  Assets:Bank:Savings 500 CNY
    fund: "储蓄"
  Equity:Init -2500 CNY

2026-03-10 * "转入储蓄"
  Assets:Bank:Daily -200 CNY
    fund: "自由资金"
  Assets:Bank:Savings 200 CNY
    fund: "储蓄"

2026-04-05 * "从储蓄消费"
  Expenses:Consume:生活 50 CNY
    budget: "生活开销"
  Assets:Bank:Savings -50 CNY
    fund: "储蓄"
"""

BUDGET = """\
periods:
  '2026-03-07':
    allocation_targets:
      储蓄: 100
    expense_targets:
      生活开销: 1000
  '2026-04-19':
    allocation_targets:
      储蓄: 200
"""


def _write_case(tmp_path: Path) -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(LEDGER), encoding="utf-8")
    (tmp_path / "config.yml").write_text(new_config(CONFIG), encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")
    return tmp_path / "config.yml"


def test_salary_report_splits_allocation_by_month(tmp_path: Path) -> None:
    config = _write_case(tmp_path)

    analysis = compute(config, cycle_start="2026-03-07")

    assert analysis.status == "certified"
    assert analysis.mode == "salary"
    assert analysis.period_start.isoformat() == "2026-03-07"
    assert analysis.period_end.isoformat() == "2026-04-18"
    assert analysis.cap is not None
    assert analysis.cap.start.isoformat() == "2026-03-07"
    assert analysis.cap.end.isoformat() == "2026-04-18"

    rows = {(row.month, row.subject): row for row in analysis.allocations}
    march = rows[("2026-03", "储蓄")]
    assert march.plan == Decimal("100")
    assert march.actual == Decimal("200")
    assert march.difference == Decimal("100")
    assert march.balance == Decimal("700")
    assert march.status == "达标"

    april = rows[("2026-04", "储蓄")]
    assert april.plan == Decimal("200")
    assert april.actual == Decimal("-50")
    assert april.difference == Decimal("-250")
    assert april.balance == Decimal("650")
    assert april.status == "未达标"

    assert analysis.limits[0].plan == Decimal("1000")
    assert analysis.limits[0].spent == Decimal("50")

    text = render(analysis)
    assert "发薪周期报告" in text
    assert "按自然月拆行" in text
    assert "2026-03" in text
    assert "2026-04" in text


def test_month_report_is_unchanged(tmp_path: Path) -> None:
    config = _write_case(tmp_path)

    analysis = compute(config, "2026-03")

    assert analysis.mode == "month"
    assert analysis.period_start.isoformat() == "2026-03-01"
    assert analysis.period_end.isoformat() == "2026-03-31"
    assert analysis.allocations[0].month == "2026-03"


def test_cli_accepts_cycle(tmp_path: Path, capsys) -> None:
    from budget_tool.cli import main

    config = _write_case(tmp_path)

    code = main(["report", "--config", str(config), "--cycle", "2026-03-07"])

    assert code == 0
    assert "发薪周期报告" in capsys.readouterr().out
