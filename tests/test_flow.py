"""流水账户（kind: flow）的统一接口测试。"""

import textwrap
from decimal import Decimal
from pathlib import Path

import pytest

from budget_tool.engine import compute
from config_util import new_config
from budget_tool.errors import InputError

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

LEDGER = """\
option "operating_currency" "CNY"
2026-01-01 open Assets:Bank CNY
2026-01-01 open Assets:Fund CNY
2026-01-01 open Equity:Init CNY

2026-02-28 * "期初"
  Assets:Bank 1000 CNY
  Equity:Init -1000 CNY

2026-03-10 * "申购"
  Assets:Bank -200 CNY
    fund: "投资"
  Assets:Fund 200 CNY
    fund: "投资"
"""

BUDGET = """\
periods:
  '2026-03':
    allocation_targets:
      投资: 0
"""


def _write(
    tmp_path: Path,
    *,
    ledger: str = LEDGER,
    opening: str = "投资: '1000'",
    flow_payable: bool = False,
) -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(ledger), encoding="utf-8")
    opening_lines = textwrap.indent(opening, "      ")
    config = CONFIG + f"""
accounts:
  Assets:Fund:
    kind: flow
    fund: 投资
    payable: {str(flow_payable).lower()}

opening:
  Assets:Bank:
    CNY:
{opening_lines}
"""
    (tmp_path / "config.yml").write_text(new_config(config), encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")
    return tmp_path / "config.yml"


def test_purchase_moves_cash_to_flow_book_without_g(tmp_path: Path) -> None:
    analysis = compute(_write(tmp_path), "2026-03")

    assert analysis.status == "certified"
    balances = {(row.account, row.subject): row.amount for row in analysis.balances}
    assert balances == {("Assets:Bank", "投资"): Decimal("800")}
    assert {(row.account, row.subject, row.amount) for row in analysis.flow_books} == {
        ("Assets:Fund", "投资", Decimal("200"))
    }
    assert {(event.kind, event.amount) for event in analysis.flow_events} == {
        ("purchase", Decimal("200"))
    }
    allocation = analysis.allocations[0]
    assert allocation.actual == Decimal("0")
    assert "【流水账户】" in __import__("budget_tool.report", fromlist=["render"]).render(analysis)


def test_redemption_can_make_flow_book_negative(tmp_path: Path) -> None:
    ledger = """\
    option "operating_currency" "CNY"
    2026-01-01 open Assets:Bank CNY
    2026-01-01 open Assets:Fund CNY

    2026-03-10 * "赎回"
      Assets:Bank 2.89 CNY
        fund: "投资"
      Assets:Fund -2.89 CNY
        fund: "投资"
    """
    analysis = compute(
        _write(tmp_path, ledger=ledger, opening="投资: '0'"),
        "2026-03",
    )

    assert analysis.status == "certified"
    assert analysis.flow_books[0].amount == Decimal("-2.89")
    assert analysis.allocations[0].actual == Decimal("0")


def test_purpose_change_is_allowed_and_counts_g(tmp_path: Path) -> None:
    ledger = """\
    option "operating_currency" "CNY"
    2026-01-01 open Assets:Bank CNY
    2026-01-01 open Assets:Fund CNY
    2026-01-01 open Equity:Init CNY

    2026-02-28 * "期初"
      Assets:Bank 1000 CNY
      Equity:Init -1000 CNY

    2026-03-10 * "跨用途申购"
      Assets:Bank -200 CNY
        fund: "自由资金"
      Assets:Fund 200 CNY
        fund: "投资"
    """
    analysis = compute(_write(tmp_path, ledger=ledger, opening="自由资金: '1000'"), "2026-03")

    assert analysis.status == "certified"
    balances = {(row.account, row.subject): row.amount for row in analysis.balances}
    assert balances == {("Assets:Bank", "自由资金"): Decimal("800")}
    assert analysis.flow_books[0].amount == Decimal("200")
    assert analysis.allocations[0].actual == Decimal("200")


def test_balance_cash_insufficient_is_pending(tmp_path: Path) -> None:
    ledger = LEDGER.replace("Assets:Bank -200 CNY", "Assets:Bank -2000 CNY").replace(
        "Assets:Fund 200 CNY", "Assets:Fund 2000 CNY"
    )
    analysis = compute(
        _write(tmp_path, ledger=ledger),
        "2026-03",
    )

    assert analysis.status == "pending"
    issue = analysis.issues[0]
    assert issue.code == "VOLUNTARY_NEGATIVE"
    text = "\n".join(issue.details)
    assert "交易前账户余额" in text
    assert "Assets:Bank" in text
    assert "投资" in text
    assert "1000.00" in text


def test_flow_account_cannot_be_payable(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="不能设置 payable"):
        compute(_write(tmp_path, flow_payable=True), "2026-03")


def test_multi_purpose_flow_account_is_supported(tmp_path: Path) -> None:
    ledger = """\
    option "operating_currency" "CNY"
    2026-01-01 open Assets:Bank CNY
    2026-01-01 open Assets:Fund CNY
    2026-01-01 open Equity:Init CNY

    2026-02-28 * "期初"
      Assets:Bank 1956.82 CNY
      Equity:Init -1956.82 CNY

    2026-03-10 * "多用途申购"
      Assets:Bank -1956.82 CNY
        fund: "储蓄756.82，额外储蓄1200"
      Assets:Fund 1956.82 CNY
        fund: "储蓄756.82，额外储蓄1200"
    """
    analysis = compute(
        _write(
            tmp_path,
            ledger=ledger,
            opening="储蓄: '756.82'\n额外储蓄: '1200'",
        ),
        "2026-03",
    )

    assert analysis.status == "certified"
    assert {(row.subject, row.amount) for row in analysis.flow_books} == {
        ("储蓄", Decimal("756.82")),
        ("额外储蓄", Decimal("1200")),
    }
    assert {(event.subject, event.amount) for event in analysis.flow_events} == {
        ("储蓄", Decimal("756.82")),
        ("额外储蓄", Decimal("1200")),
    }
