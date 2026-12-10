"""里程碑 2.5：负债、还款、借入和预算外边界。"""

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

BASE_BUDGET = """\
periods:
  '2026-03': {}
"""


def _write_case(
    tmp_path: Path,
    ledger: str,
    *,
    opening: str = "",
    budget: str = BASE_BUDGET,
) -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(ledger), encoding="utf-8")
    config = BASE_CONFIG
    if opening:
        config = config.replace(
            "\ncycle:\n",
            "\nopening:\n" + textwrap.indent(opening, "  ") + "\ncycle:\n",
        )
    (tmp_path / "config.yml").write_text(new_config(config), encoding="utf-8")
    (tmp_path / "budget.yml").write_text(budget, encoding="utf-8")
    return tmp_path / "config.yml"


def _balances(analysis) -> dict[tuple[str, str], Decimal]:
    return {(row.account, row.subject): row.amount for row in analysis.balances}


def test_example_18_card_purchase_and_payment(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-01-01 open Assets:Bank:Daily CNY
        2026-01-01 open Equity:Init CNY
        2026-01-01 open Expenses:Consume:生活 CNY
        2026-01-01 open Liabilities:CreditCard CNY

        2026-02-28 * "期初"
          Assets:Bank:Daily 1000 CNY
          Equity:Init -1000 CNY

        2026-03-01 * "商场" "刷卡"
          Expenses:Consume:生活 100 CNY
            budget: "生活开销"
          Liabilities:CreditCard -100 CNY
            budget: "信用卡"

        2026-03-20 * "还款"
          Liabilities:CreditCard 100 CNY
            budget: "信用卡"
          Assets:Bank:Daily -100 CNY
            fund: "生活费"
        """,
        opening="""\
        Assets:Bank:Daily:
          CNY:
            生活费: '1000'
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    assert _balances(analysis) == {("Assets:Bank:Daily", "生活费"): Decimal("900")}
    assert {(row.subject, row.amount) for row in analysis.expenses} == {
        ("生活开销", Decimal("100"))
    }
    assert analysis.debts == ()
    # 刷卡消费产生负债，按新口径计入借入；还款计入还债。
    assert analysis.debt_borrowed == Decimal("100")
    assert analysis.debt_repaid == Decimal("100")
    text = render(analysis)
    assert "【本期负债】" in text
    assert "借入：100.00" in text
    assert "还债：100.00" in text


def test_example_g_repayment_to_wrong_debt_subject_is_pending(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-01-01 open Assets:Bank:Daily CNY
        2026-01-01 open Equity:Init CNY
        2026-01-01 open Expenses:Consume:生活 CNY
        2026-01-01 open Liabilities:CreditCard CNY

        2026-02-28 * "期初"
          Assets:Bank:Daily 1000 CNY
          Equity:Init -1000 CNY

        2026-03-01 * "商场" "刷卡"
          Expenses:Consume:生活 100 CNY
            budget: "生活开销"
          Liabilities:CreditCard -100 CNY
            budget: "信用卡"

        2026-03-20 * "还款"
          Liabilities:CreditCard 100 CNY
            budget: "旅游"
          Assets:Bank:Daily -100 CNY
            fund: "生活费"
        """,
        opening="""\
        Assets:Bank:Daily:
          CNY:
            生活费: '1000'
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "pending"
    assert analysis.issues[0].code == "DEBT_OVERPAID"
    assert analysis.balances == ()


def test_borrowing_records_debt_and_cash(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-01-01 open Assets:Bank:Daily CNY
        2026-01-01 open Liabilities:CreditCard CNY

        2026-03-01 * "借入"
          Assets:Bank:Daily 100 CNY
            fund: "生活费"
          Liabilities:CreditCard -100 CNY
            budget: "信用卡"
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    assert _balances(analysis) == {("Assets:Bank:Daily", "生活费"): Decimal("100")}
    assert {(row.subject, row.amount) for row in analysis.debts} == {
        ("信用卡", Decimal("100"))
    }
    assert analysis.debt_borrowed == Decimal("100")
    assert analysis.debt_repaid == Decimal("0")


def test_example_9_boundary_and_unbudgeted(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-03-01 open Assets:Cash CNY
        2026-03-01 open Income:Others CNY
        2026-03-01 open Expenses:Daily:零食 CNY

        2026-03-02 * "意外之喜" "捡钱了"
          Assets:Cash 100 CNY
            fund: "-"
          Income:Others -100 CNY
            budget: "-"

        2026-03-03 * "意外之喜" "买零食"
          Expenses:Daily:零食 50 CNY
            budget: "生活开销"
          Assets:Cash -50 CNY
            fund: "-"
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    assert analysis.balances == ()
    assert {(row.subject, row.amount) for row in analysis.expenses} == {
        ("生活开销", Decimal("50"))
    }
    assert {(row.account, row.amount) for row in analysis.unbudgeted} == {
        ("Assets:Cash", Decimal("50"))
    }
    assert "【预算外】" in render(analysis)
