"""M4a：证券买入与按成本持仓。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.engine import compute
from budget_tool.report import render

CONFIG = """\
ledger:
  path: main.bean
  cutover: '2026-03-01'
  accounts:
    Assets:Sec:
      kind: securities
      fund: 投资
    Assets:Cash:
      kind: balance
      fund: 投资
  opening:
    Assets:Cash:
      CNY:
        投资: '1000'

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


def test_security_buy_is_held_at_cost(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Cash CNY
            2026-01-01 open Assets:Sec SEC_159915
            2026-01-01 open Equity:Init CNY
            2026-01-01 open Expenses:Fee CNY

            2026-02-28 * "期初"
              Assets:Cash 1000 CNY
              Equity:Init -1000 CNY

            2026-03-10 * "证券买入"
              Assets:Sec 100 SEC_159915 {3.00 CNY}
                fund: "投资"
              Assets:Cash -300.10 CNY
                fund: "投资"
              Expenses:Fee 0.10 CNY
                budget: "投资费用"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")

    analysis = compute(tmp_path / "config.yml", "2026-03")

    assert analysis.status == "certified"
    assert [(row.symbol, row.fund, row.quantity, row.cost) for row in analysis.securities] == [
        ("SEC_159915", "投资", Decimal("100"), Decimal("300.00"))
    ]
    balances = {
        (row.account, row.subject, row.currency): row.amount
        for row in analysis.balances
    }
    assert balances[("Assets:Cash", "投资", "CNY")] == Decimal("699.90")
    text = render(analysis)
    assert "【证券持仓（按成本）】" in text
    assert "SEC_159915" in text


def test_security_sell_realizes_gain_and_keeps_lot_cost(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Cash CNY
            2026-01-01 open Assets:Sec SEC_159915
            2026-01-01 open Equity:Init CNY
            2026-01-01 open Expenses:Fee CNY
            2026-01-01 open Income:Gain CNY

            2026-02-28 * "期初"
              Assets:Cash 1000 CNY
              Equity:Init -1000 CNY

            2026-03-10 * "买入"
              Assets:Sec 100 SEC_159915 {3.00 CNY}
                fund: "投资"
              Assets:Cash -300.10 CNY
                fund: "投资"
              Expenses:Fee 0.10 CNY
                budget: "投资费用"

            2026-03-20 * "卖出"
              Assets:Sec -40 SEC_159915 {3.00 CNY} @ 3.10 CNY
                fund: "投资"
              Assets:Cash 123.90 CNY
                fund: "投资"
              Expenses:Fee 0.10 CNY
                budget: "投资费用"
              Income:Gain -4.00 CNY
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")

    analysis = compute(tmp_path / "config.yml", "2026-03")

    assert analysis.status == "certified"
    assert [(row.quantity, row.cost) for row in analysis.securities] == [
        (Decimal("60"), Decimal("180.00"))
    ]
    assert [(row.symbol, row.amount) for row in analysis.securities_realized] == [
        ("SEC_159915", Decimal("4.00"))
    ]
    balances = {
        (row.account, row.subject, row.currency): row.amount
        for row in analysis.balances
    }
    assert balances[("Assets:Cash", "投资", "CNY")] == Decimal("823.80")
    text = render(analysis)
    assert "【证券已实现盈亏】" in text
    assert "SEC_159915" in text


def test_security_split_changes_quantity_and_unit_cost(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Cash CNY
            2026-01-01 open Assets:Sec SEC_159516
            2026-01-01 open Equity:Init CNY
            2026-01-01 open Expenses:Fee CNY

            2026-02-28 * "期初"
              Assets:Cash 1000 CNY
              Equity:Init -1000 CNY

            2026-03-10 * "买入"
              Assets:Sec 200 SEC_159516 {1.771 CNY}
                fund: "投资"
              Assets:Cash -354.30 CNY
                fund: "投资"
              Expenses:Fee 0.10 CNY
                budget: "投资费用"

            2026-03-11 * "份额分拆"
              Assets:Sec -200 SEC_159516 {1.771 CNY}
                fund: "投资"
              Assets:Sec 400 SEC_159516 {0.8855 CNY}
                fund: "投资"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")

    analysis = compute(tmp_path / "config.yml", "2026-03")

    assert analysis.status == "certified"
    assert [(row.quantity, row.cost, row.cost_unit) for row in analysis.securities] == [
        (Decimal("400"), Decimal("354.20"), Decimal("0.8855"))
    ]
    assert analysis.securities_realized == ()


def test_repo_maturity_without_price_uses_income(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Cash CNY
            2026-01-01 open Assets:Sec SEC_131810
            2026-01-01 open Equity:Init CNY
            2026-01-01 open Expenses:Fee CNY
            2026-01-01 open Income:Interest CNY

            2026-02-28 * "期初"
              Assets:Cash 20000 CNY
              Equity:Init -20000 CNY

            2026-03-10 * "逆回购"
              Assets:Sec 100 SEC_131810 {100 CNY}
                fund: "投资"
              Assets:Cash -10000.10 CNY
                fund: "投资"
              Expenses:Fee 0.10 CNY
                budget: "投资费用"

            2026-03-11 * "逆回购到期"
              Assets:Sec -100 SEC_131810 {100 CNY}
                fund: "投资"
              Assets:Cash 10000.44 CNY
                fund: "投资"
              Income:Interest -0.44 CNY
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(
        CONFIG.replace("投资: '1000'", "投资: '20000'"), encoding="utf-8"
    )
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")

    analysis = compute(tmp_path / "config.yml", "2026-03")

    assert analysis.status == "certified"
    assert analysis.securities == ()
    assert [(row.symbol, row.amount) for row in analysis.securities_realized] == [
        ("SEC_131810", Decimal("0.44"))
    ]


def test_security_sell_can_contain_multiple_cost_lots(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Cash CNY
            2026-01-01 open Assets:Sec SEC_159915
            2026-01-01 open Equity:Init CNY

            2026-02-28 * "期初"
              Assets:Cash 1000 CNY
              Equity:Init -1000 CNY

            2026-03-10 * "买入1"
              Assets:Sec 100 SEC_159915 {3.00 CNY}
                fund: "投资"
              Assets:Cash -300 CNY
                fund: "投资"

            2026-03-11 * "买入2"
              Assets:Sec 100 SEC_159915 {4.00 CNY}
                fund: "投资"
              Assets:Cash -400 CNY
                fund: "投资"

            2026-03-20 * "多批次卖出"
              Assets:Sec -100 SEC_159915 {3.00 CNY} @ 3.50 CNY
                fund: "投资"
              Assets:Sec -100 SEC_159915 {4.00 CNY} @ 3.50 CNY
                fund: "投资"
              Assets:Cash 700 CNY
                fund: "投资"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")

    analysis = compute(tmp_path / "config.yml", "2026-03")

    assert analysis.status == "certified"
    assert analysis.securities == ()
    assert analysis.securities_realized[0].amount == Decimal("0")


def test_security_sell_can_mix_funding_sources(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Cash CNY
            2026-01-01 open Assets:Sec SEC_164701
            2026-01-01 open Equity:Init CNY
            2026-01-01 open Expenses:Fee CNY
            2026-01-01 open Income:Gain CNY

            2026-02-28 * "期初"
              Assets:Cash 2000 CNY
              Equity:Init -2000 CNY

            2026-03-10 * "贷款买入"
              Assets:Sec 538 SEC_164701 {1.842 CNY}
                fund: "留存资金贷款"
              Assets:Cash -990.996 CNY
                fund: "留存资金贷款"

            2026-03-11 * "投资买入1"
              Assets:Sec 5 SEC_164701 {1.857 CNY}
                fund: "投资"
              Assets:Cash -9.285 CNY
                fund: "投资"

            2026-03-12 * "投资买入2"
              Assets:Sec 5 SEC_164701 {1.804 CNY}
                fund: "投资"
              Assets:Cash -9.02 CNY
                fund: "投资"

            2026-03-20 * "混合资金卖出"
              Assets:Sec -538 SEC_164701 {1.842 CNY} @ 1.859 CNY
                fund: "留存资金贷款"
              Assets:Sec -5 SEC_164701 {1.857 CNY} @ 1.859 CNY
                fund: "投资"
              Assets:Sec -5 SEC_164701 {1.804 CNY} @ 1.859 CNY
                fund: "投资"
              Assets:Cash 1000.04 CNY
                fund: "留存资金贷款"
              Assets:Cash 18.59 CNY
              Expenses:Fee 0.102 CNY
              Income:Gain -9.43 CNY
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(
        CONFIG.replace(
            "投资: '1000'",
            "投资: '1000'\n        留存资金贷款: '1000'",
        ),
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")

    analysis = compute(tmp_path / "config.yml", "2026-03")

    assert analysis.status == "certified"
    assert analysis.securities == ()
    gains = {row.fund: row.amount for row in analysis.securities_realized}
    assert set(gains) == {"留存资金贷款", "投资"}
    assert sum(gains.values(), Decimal("0")) == Decimal("9.431")


def test_no_fund_cash_leg_uses_account_default_not_largest_fund(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Cash CNY
            2026-01-01 open Assets:Sec SEC_000001
            2026-01-01 open Equity:Init CNY
            2026-01-01 open Income:Gain CNY

            2026-02-28 * "期初"
              Assets:Cash 2000 CNY
              Equity:Init -2000 CNY

            2026-03-10 * "储蓄买入"
              Assets:Sec 100 SEC_000001 {10 CNY}
                fund: "储蓄"
              Assets:Cash -1000 CNY
                fund: "储蓄"

            2026-03-11 * "投资买入"
              Assets:Sec 1 SEC_000001 {11 CNY}
                fund: "投资"
              Assets:Cash -11 CNY
                fund: "投资"

            2026-03-20 * "默认现金腿卖出"
              Assets:Sec -100 SEC_000001 {10 CNY} @ 10 CNY
                fund: "储蓄"
              Assets:Sec -1 SEC_000001 {11 CNY} @ 10 CNY
                fund: "投资"
              Assets:Cash 1010 CNY
              Income:Gain 1 CNY
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(
        CONFIG.replace(
            "投资: '1000'",
            "投资: '1000'\n        储蓄: '1000'",
        ),
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")

    analysis = compute(tmp_path / "config.yml", "2026-03")

    assert analysis.status == "certified"
    balances = {(row.subject, row.amount) for row in analysis.balances}
    assert balances == {("投资", Decimal("1999"))}
