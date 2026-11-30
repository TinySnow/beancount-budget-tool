"""里程碑 3c：同日顺序、多腿收入、零金额和混合收入负债。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.chronology import order_same_day
from budget_tool.engine import compute
from config_util import new_config
from budget_tool.ledger import load_ledger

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
"""


def _write(tmp_path: Path, ledger: str, opening: str = "") -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(ledger), encoding="utf-8")
    config = CONFIG
    if opening:
        config += "\nopening:\n" + textwrap.indent(opening, "  ")
    (tmp_path / "config.yml").write_text(new_config(config), encoding="utf-8")
    (tmp_path / "budget.yml").write_text(
        "periods:\n  '2026-03': {}\n", encoding="utf-8"
    )
    return tmp_path / "config.yml"


def test_budget_order_sorts_marked_transaction_first(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:A CNY
            2026-01-01 open Assets:B CNY
            2026-01-01 open Assets:C CNY
            2026-01-01 open Assets:D CNY
            2026-01-01 open Equity:Init CNY

            2026-02-28 * "期初"
              Assets:A 1000 CNY
              Equity:Init -1000 CNY

            2026-03-10 * "先写的交易"
              Assets:C -100 CNY
                fund: "自由资金"
              Assets:D 100 CNY
                fund: "自由资金"

            2026-03-10 * "后写但先执行"
              budget-order: -1
              Assets:A -100 CNY
                fund: "自由资金"
              Assets:B 100 CNY
                fund: "自由资金"
            """
        ),
        encoding="utf-8",
    )
    transactions, _opening, _issues = load_ledger(
        tmp_path / "main.bean",
        __import__("datetime").date(2026, 3, 1),
        __import__("datetime").date(2026, 3, 31),
        "CNY",
    )

    ordered = order_same_day(transactions)

    assert ordered[0].narration == "后写但先执行"


def test_zero_amount_transaction_is_ignored(tmp_path: Path) -> None:
    config = _write(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-03-01 open Assets:Cash CNY
        2026-03-01 open Income:Cashback CNY

        2026-03-02 * "活动赠送"
          Assets:Cash 0.00 CNY
          Income:Cashback -0.00 CNY
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    assert analysis.balances == ()


def test_multi_asset_income(tmp_path: Path) -> None:
    config = _write(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-01-01 open Assets:A CNY
        2026-01-01 open Assets:B CNY
        2026-01-01 open Equity:Init CNY
        2026-01-01 open Income:Finance CNY

        2026-02-28 * "期初"
          Assets:A 1000 CNY
          Equity:Init -1000 CNY

        2026-03-10 * "赎回"
          Assets:A -100 CNY
            fund: "投资"
          Assets:B 110 CNY
            fund: "投资"
          Income:Finance -10 CNY
            budget: "投资"
        """,
        opening="""\
        Assets:A:
          CNY:
            投资: '1000'
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    balances = {(row.account, row.subject): row.amount for row in analysis.balances}
    assert balances == {
        ("Assets:A", "投资"): Decimal("900"),
        ("Assets:B", "投资"): Decimal("110"),
    }


def test_income_with_liability(tmp_path: Path) -> None:
    config = _write(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-03-01 open Assets:Bank:Daily CNY
        2026-03-01 open Liabilities:Payable CNY
        2026-03-01 open Income:Work CNY

        2026-03-12 * "差旅报销"
          Assets:Bank:Daily 480 CNY
            fund: "生活费"
          Liabilities:Payable -240 CNY
            budget: "同事差旅费"
          Income:Work -240 CNY
            budget: "自由资金"
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    balances = {(row.account, row.subject): row.amount for row in analysis.balances}
    assert balances == {("Assets:Bank:Daily", "生活费"): Decimal("480")}
    assert {(row.subject, row.amount) for row in analysis.debts} == {
        ("同事差旅费", Decimal("240"))
    }


def test_first_pad_initializes_new_asset(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Wallet CNY
            2026-01-01 open Equity:Init CNY

            2026-03-31 pad Assets:Wallet Equity:Init
            2026-04-01 balance Assets:Wallet 71.31 CNY
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(
        """\
ledger:
  path: main.bean
  cutover: '2026-03-01'
  opening: {}
budgets: budget.yml
defaults:
  income_purpose: 自由资金
  expense_purpose: 生活费
  expense_category: 生活开销
cycle:
  mode: month
report:
  currency: CNY
""",
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text("periods:\n  '2026-03': {}\n", encoding="utf-8")

    analysis = compute(tmp_path / "config.yml", "2026-03")

    assert analysis.status == "certified"
    assert [(row.account, row.subject, row.amount) for row in analysis.balances] == [
        ("Assets:Wallet", "自由资金", Decimal("71.31"))
    ]


def test_multipurpose_income_asset_requires_explicit_fund(tmp_path: Path) -> None:
    ledger = """\
    option "operating_currency" "CNY"
    2026-01-01 open Assets:Cash CNY
    2026-01-01 open Equity:Init CNY
    2026-01-01 open Income:Other CNY

    2026-02-28 * "期初"
      Assets:Cash 200 CNY
      Equity:Init -200 CNY

    2026-03-10 * "收入"
      Assets:Cash 50 CNY
      Income:Other -50 CNY
    """
    config = _write(
        tmp_path,
        ledger,
        opening="Assets:Cash:\n  CNY:\n    自由资金: '100'\n    生活费: '100'",
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "pending"
    assert analysis.issues[0].code == "FUND_SOURCE_AMBIGUOUS"


def test_multipurpose_income_with_explicit_fund_is_certified(tmp_path: Path) -> None:
    ledger = """\
    option "operating_currency" "CNY"
    2026-01-01 open Assets:Cash CNY
    2026-01-01 open Equity:Init CNY
    2026-01-01 open Income:Other CNY

    2026-02-28 * "期初"
      Assets:Cash 200 CNY
      Equity:Init -200 CNY

    2026-03-10 * "收入"
      Assets:Cash 50 CNY
        fund: "自由资金"
      Income:Other -50 CNY
    """
    config = _write(
        tmp_path,
        ledger,
        opening="Assets:Cash:\n  CNY:\n    自由资金: '100'\n    生活费: '100'",
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"


def test_multipurpose_expense_asset_requires_explicit_fund(tmp_path: Path) -> None:
    ledger = """\
    option "operating_currency" "CNY"
    2026-01-01 open Assets:Cash CNY
    2026-01-01 open Equity:Init CNY
    2026-01-01 open Expenses:Food CNY

    2026-02-28 * "期初"
      Assets:Cash 200 CNY
      Equity:Init -200 CNY

    2026-03-10 * "消费"
      Expenses:Food 50 CNY
      Assets:Cash -50 CNY
    """
    config = _write(
        tmp_path,
        ledger,
        opening="Assets:Cash:\n  CNY:\n    自由资金: '100'\n    生活费: '100'",
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "pending"
    assert analysis.issues[0].code == "FUND_SOURCE_AMBIGUOUS"


def test_balance_details_omit_zero_subjects(tmp_path: Path) -> None:
    ledger = """\
    option "operating_currency" "CNY"
    2026-01-01 open Assets:Bank:A CNY
    2026-01-01 open Assets:Bank:B CNY
    2026-01-01 open Equity:Init CNY

    2026-02-28 * "期初"
      Assets:Bank:A 100 CNY
      Equity:Init -100 CNY

    2026-03-10 * "转出超过余额"
      Assets:Bank:A -150 CNY
        fund: "生活费"
      Assets:Bank:B 150 CNY
        fund: "生活费"
    """
    config = _write(
        tmp_path,
        ledger,
        opening="Assets:Bank:A:\n  CNY:\n    生活费: '100'\n    旅游: '0'\n    投资: '0'",
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "pending"
    details = "\n".join(analysis.issues[0].details)
    assert "生活费" in details
    assert "旅游" not in details
    assert "投资" not in details
