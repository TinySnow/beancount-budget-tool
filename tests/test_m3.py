"""里程碑 3：日期键周期、限额继承和最多可花。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.engine import compute
from config_util import new_config
from budget_tool.report import render

BASE_CONFIG = """\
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
"""

LEDGER = """\
option "operating_currency" "CNY"
2026-01-01 open Assets:Bank:Daily CNY
2026-01-01 open Equity:Init CNY
2026-01-01 open Expenses:Consume:生活 CNY

2026-02-28 * "期初"
  Assets:Bank:Daily 1000 CNY
  Equity:Init -1000 CNY

2026-03-10 * "超市"
  Expenses:Consume:生活 300 CNY
    budget: "生活开销"
  Assets:Bank:Daily -300 CNY

2026-04-05 * "超市"
  Expenses:Consume:生活 500 CNY
    budget: "生活开销"
  Assets:Bank:Daily -500 CNY
"""

BUDGET = """\
periods:
  '2026-03-07':
    allocation_targets:
      储蓄: 300
    expense_targets:
      生活开销: 1200
  '2026-04':
    allocation_targets:
      储蓄: 500
"""


def _write_case(
    tmp_path: Path,
    *,
    budget: str = BUDGET,
    ledger: str = LEDGER,
) -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(ledger), encoding="utf-8")
    config = BASE_CONFIG.replace(
        "\ncycle:\n",
        "\nopening:\n  Assets:Bank:Daily:\n    CNY:\n      生活费: '1000'\n\ncycle:\n",
    )
    (tmp_path / "config.yml").write_text(new_config(config), encoding="utf-8")
    (tmp_path / "budget.yml").write_text(budget, encoding="utf-8")
    return tmp_path / "config.yml"


def test_month_report_uses_cap_period_not_calendar_month(tmp_path: Path) -> None:
    config = _write_case(tmp_path)

    march = compute(config, "2026-03")

    assert march.status == "certified"
    assert march.cap is not None
    assert march.cap.start.isoformat() == "2026-03-07"
    assert march.cap.end is None
    row = march.limits[0]
    assert row.plan == Decimal("1200")
    assert row.spent == Decimal("300")
    assert row.theoretical == Decimal("900")
    assert row.actual == Decimal("700")
    assert row.carryover == Decimal("1000")
    assert row.max_spendable == Decimal("700")
    assert row.status == "正常"

    april = compute(config, "2026-04")
    row = april.limits[0]
    assert april.cap is not None
    assert april.cap.start.isoformat() == "2026-03-07"
    assert row.spent == Decimal("800")
    assert row.theoretical == Decimal("400")
    assert row.actual == Decimal("200")
    assert row.max_spendable == Decimal("200")


def test_month_key_does_not_split_cap_or_start_one(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        budget="""\
periods:
  '2026-03':
    allocation_targets:
      储蓄: 300
""",
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    assert analysis.cap is None
    assert analysis.limits == ()
    assert "周期未开始" in render(analysis)


def test_null_target_is_pending(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        budget="""\
periods:
  '2026-03-07':
    expense_targets:
      生活开销: null
""",
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "pending"
    assert analysis.issues[0].code == "TARGET_NULL"


def test_not_assessed_shows_actual_without_limit(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        budget="""\
periods:
  '2026-03-07':
    expense_targets:
      生活开销: not_assessed
""",
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    row = analysis.limits[0]
    assert row.plan is None
    assert row.max_spendable is None
    assert row.status == "不考核"
    text = render(analysis)
    assert "不考核" in text


def test_category_target_includes_child_spending(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        budget="""\
periods:
  '2026-03-07':
    expense_targets:
      生活开销: 1200
""",
        ledger="""\
option "operating_currency" "CNY"
2026-01-01 open Assets:Bank:Daily CNY
2026-01-01 open Equity:Init CNY
2026-01-01 open Expenses:Consume:生活:交通 CNY

2026-02-28 * "期初"
  Assets:Bank:Daily 1000 CNY
  Equity:Init -1000 CNY

2026-03-10 * "地铁"
  Expenses:Consume:生活:交通 300 CNY
    budget: "生活开销.交通"
  Assets:Bank:Daily -300 CNY
""",
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    assert analysis.limits[0].spent == Decimal("300")


def test_new_date_key_starts_new_cap_and_inherits_targets(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        budget="""\
periods:
  '2026-03-07':
    expense_targets:
      生活开销: 1200
  '2026-04-19':
    allocation_targets:
      储蓄: 500
""",
    )

    analysis = compute(config, "2026-04")

    assert analysis.status == "certified"
    assert analysis.cap is not None
    assert analysis.cap.start.isoformat() == "2026-04-19"
    row = analysis.limits[0]
    assert row.plan == Decimal("1200")
    assert row.spent == Decimal("0")
