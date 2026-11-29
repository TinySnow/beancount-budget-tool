"""里程碑 3b-1：自然月增值目标。"""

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
2026-01-01 open Assets:Bank:Savings CNY
2026-01-01 open Equity:Init CNY
2026-01-01 open Expenses:Consume:生活 CNY

2026-02-28 * "期初"
  Assets:Bank:Daily 1000 CNY
  Equity:Init -1000 CNY

2026-02-28 * "期初"
  Assets:Bank:Savings 500 CNY
  Equity:Init -500 CNY

2026-03-05 * "转入储蓄"
  Assets:Bank:Daily -200 CNY
    fund: "自由资金"
  Assets:Bank:Savings 200 CNY
    fund: "储蓄"

2026-03-15 * "从储蓄消费"
  Expenses:Consume:生活 50 CNY
    budget: "生活开销"
  Assets:Bank:Savings -50 CNY
    fund: "储蓄"
"""


def _write_case(tmp_path: Path, budget: str) -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(LEDGER), encoding="utf-8")
    config = BASE_CONFIG.replace(
        "\ncycle:\n",
        """\
opening:
  Assets:Bank:Daily:
    CNY:
      自由资金: '1000'
  Assets:Bank:Savings:
    CNY:
      储蓄: '500'

cycle:
""",
    )
    (tmp_path / "config.yml").write_text(new_config(config), encoding="utf-8")
    (tmp_path / "budget.yml").write_text(textwrap.dedent(budget), encoding="utf-8")
    return tmp_path / "config.yml"


def test_allocation_month_merge_and_actual_g(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        purposes:
          - 投资
        periods:
          '2026-03':
            allocation_targets:
              储蓄: 100
          '2026-03-10':
            allocation_targets:
              储蓄: 200
              投资: 100
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    rows = {row.subject: row for row in analysis.allocations}
    assert rows["储蓄"].plan == Decimal("200")
    assert rows["储蓄"].actual == Decimal("150")
    assert rows["储蓄"].difference == Decimal("-50")
    assert rows["储蓄"].balance == Decimal("650")
    assert rows["储蓄"].status == "未达标"
    assert rows["投资"].plan == Decimal("100")
    assert rows["投资"].actual == Decimal("0")
    assert rows["投资"].difference == Decimal("-100")
    assert rows["投资"].balance == Decimal("0")
    assert rows["投资"].status == "未达标"
    text = render(analysis)
    assert "【增值目标（自然月）】" in text
    assert "未达标" in text


def test_allocation_not_assessed(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        periods:
          '2026-03':
            allocation_targets:
              储蓄: not_assessed
        """,
    )

    analysis = compute(config, "2026-03")

    row = {row.subject: row for row in analysis.allocations}["储蓄"]
    assert row.plan is None
    assert row.difference is None
    assert row.status == "不考核"


def test_allocation_null_is_pending(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        periods:
          '2026-03':
            allocation_targets:
              储蓄: null
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "pending"
    assert analysis.issues[0].code == "ALLOCATION_TARGET_NULL"


def test_no_allocation_targets_shows_empty_section(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        periods:
          '2026-03': {}
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.allocations == ()
    assert "没有设增值目标的科目" in render(analysis)
