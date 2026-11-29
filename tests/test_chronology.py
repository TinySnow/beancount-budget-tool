"""同日资金链的依赖排序。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.engine import compute
from config_util import new_config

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
  Assets:Bank:A:
    CNY:
      自由资金: '1000'
"""

LEDGER = """\
option "operating_currency" "CNY"
2026-01-01 open Assets:Bank:A CNY
2026-01-01 open Assets:Bank:B CNY
2026-01-01 open Assets:Bank:C CNY
2026-01-01 open Equity:Init CNY

2026-02-28 * "期初"
  Assets:Bank:A 1000 CNY
  Equity:Init -1000 CNY

2026-03-10 * "B 到 C"
  Assets:Bank:B -100 CNY
    fund: "自由资金"
  Assets:Bank:C 100 CNY
    fund: "自由资金"

2026-03-10 * "A 到 B"
  Assets:Bank:A -100 CNY
    fund: "自由资金"
  Assets:Bank:B 100 CNY
    fund: "自由资金"
"""


def test_same_day_chain_is_reordered(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(textwrap.dedent(LEDGER), encoding="utf-8")
    (tmp_path / "config.yml").write_text(new_config(CONFIG), encoding="utf-8")
    (tmp_path / "budget.yml").write_text(
        "periods:\n  '2026-03': {}\n", encoding="utf-8"
    )

    analysis = compute(tmp_path / "config.yml", "2026-03")

    assert analysis.status == "certified"
    balances = {(row.account, row.subject): row.amount for row in analysis.balances}
    assert balances == {
        ("Assets:Bank:A", "自由资金"): Decimal("900"),
        ("Assets:Bank:C", "自由资金"): Decimal("100"),
    }


def test_same_day_liability_creation_before_repayment(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Bank CNY
            2026-01-01 open Equity:Init CNY
            2026-01-01 open Expenses:Consume CNY
            2026-01-01 open Liabilities:Card CNY

            2026-02-28 * "期初"
              Assets:Bank 1000 CNY
              Equity:Init -1000 CNY

            2026-03-10 * "先写还款"
              Liabilities:Card 100 CNY
                budget: "信用卡"
              Assets:Bank -100 CNY
                fund: "生活费"

            2026-03-10 * "后写刷卡"
              Expenses:Consume 100 CNY
                budget: "生活开销"
              Liabilities:Card -100 CNY
                budget: "信用卡"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(
        new_config(
            CONFIG.replace("  Assets:Bank:A:", "  Assets:Bank:").replace(
                "      自由资金: '1000'", "      生活费: '1000'"
            )
        ),
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text("periods:\n  '2026-03': {}\n", encoding="utf-8")

    analysis = compute(tmp_path / "config.yml", "2026-03")

    assert analysis.status == "certified"
    assert analysis.debts == ()
