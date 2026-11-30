"""非报告币种：原币余额、换汇、外币消费。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.engine import compute
from budget_tool.report import render

CONFIG = """\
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

cycle:
  mode: month

report:
  currency: CNY
"""

BUDGET = """\
periods:
  '2026-03': {}
"""


def _write(tmp_path: Path, ledger: str) -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(ledger), encoding="utf-8")
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")
    return tmp_path / "config.yml"


def test_fx_swap_is_internal_and_keeps_both_currencies(tmp_path: Path) -> None:
    ledger = """\
    option "operating_currency" "CNY"
    2026-01-01 open Assets:Bank CNY,JPY
    2026-01-01 open Equity:Init CNY

    2026-02-28 * "期初"
      Assets:Bank 1000 CNY
      Equity:Init -1000 CNY

    2026-03-10 * "换汇"
      Assets:Bank 10000 JPY @@ 500 CNY
        fund: "生活费"
      Assets:Bank -500 CNY
        fund: "生活费"
    """
    analysis = compute(_write(tmp_path, ledger), "2026-03")

    assert analysis.status == "certified"
    balances = {
        (row.account, row.subject, row.currency): row.amount
        for row in analysis.balances
    }
    assert balances[("Assets:Bank", "生活费", "CNY")] == Decimal("500")
    assert balances[("Assets:Bank", "生活费", "JPY")] == Decimal("10000")
    assert analysis.debt_repaid == Decimal("0")


def test_foreign_expense_is_listed_in_original_currency(tmp_path: Path) -> None:
    ledger = """\
    option "operating_currency" "CNY"
    2026-01-01 open Assets:Bank CNY,JPY
    2026-01-01 open Equity:Init CNY
    2026-01-01 open Expenses:Consume CNY,JPY

    2026-02-28 * "期初"
      Assets:Bank 1000 CNY
      Equity:Init -1000 CNY

    2026-03-10 * "换汇"
      Assets:Bank 10000 JPY @@ 500 CNY
        fund: "生活费"
      Assets:Bank -500 CNY
        fund: "生活费"

    2026-03-11 * "日本消费"
      Expenses:Consume 1000 JPY
        budget: "生活开销"
      Assets:Bank -1000 JPY
        fund: "生活费"
    """
    analysis = compute(_write(tmp_path, ledger), "2026-03")

    assert analysis.status == "certified"
    assert [(row.subject, row.currency, row.amount) for row in analysis.expenses] == [
        ("生活开销", "JPY", Decimal("1000"))
    ]
    assert analysis.expense_default == Decimal("0")
    text = render(analysis)
    assert "生活开销  JPY" in text
    assert "【外币分区（原币）】" in text
    assert "1000.00" in text
    assert "还债：0.00 CNY" in text
