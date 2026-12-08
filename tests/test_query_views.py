"""查询快照、跨期余额、错配与证券批次的端到端行为。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.model import Analysis
from budget_tool.query import (
    query_balance,
    query_flow,
    query_mismatches,
    query_securities,
    query_snapshot,
    result_to_dict,
)

BASE_LEDGER = """\
option "operating_currency" "CNY"
2026-01-01 open Assets:Bank CNY
2026-01-01 open Assets:Wallet CNY
2026-01-01 open Expenses:Food CNY
2026-01-01 open Equity:Init CNY

2026-02-28 * "期初"
  Assets:Bank 1000 CNY
  Equity:Init -1000 CNY

2026-03-05 * "转到钱包"
  Assets:Bank -100 CNY
    fund: "生活费"
  Assets:Wallet 100 CNY
    fund: "生活费"

2026-03-10 * "午饭"
  Expenses:Food 10 CNY
  Assets:Wallet -10 CNY
    fund: "生活费"

2026-04-10 * "晚饭"
  Expenses:Food 20 CNY
  Assets:Wallet -20 CNY
    fund: "生活费"
"""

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
  income_category: 自由资金

cycle:
  mode: month

report:
  currency: CNY
"""

BUDGET = """\
periods:
  '2026-03': {}
  '2026-04': {}
"""


def _write_case(tmp_path: Path, ledger: str = BASE_LEDGER) -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(ledger), encoding="utf-8")
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")
    return tmp_path / "config.yml"


def test_snapshot_uses_arbitrary_date_without_future_transactions(
    tmp_path: Path,
) -> None:
    config = _write_case(tmp_path)

    result = query_snapshot(config, "2026-03-15")

    assert not isinstance(result, Analysis)
    balances = {
        (row.account, row.subject): row.amount for row in result.rows
    }
    # 03-10 的消费已发生；04-10 的消费还没有发生。
    assert balances[("Assets:Wallet", "生活费")] == Decimal("90")
    assert balances[("Assets:Bank", "生活费")] == Decimal("900")
    assert result.as_of.isoformat() == "2026-03-15"


def test_snapshot_returns_pending_without_numbers(tmp_path: Path) -> None:
    ledger = BASE_LEDGER.replace(
        '2026-03-10 * "午饭"\n',
        '2026-03-10 * "午饭"\n  budget: "生活开销"\n',
    )
    config = _write_case(tmp_path, ledger)

    result = query_snapshot(config, "2026-03-15")

    assert isinstance(result, Analysis)
    assert result.status == "pending"
    assert result.balances == ()


def test_balance_is_cumulative_from_cutover(tmp_path: Path) -> None:
    config = _write_case(tmp_path)

    result = query_balance(
        config, "生活费", from_text="2026-03", to_text="2026-04"
    )

    assert not isinstance(result, Analysis)
    totals = {row.currency: row for row in result.totals}
    assert totals["CNY"].opening == Decimal("1000")
    assert totals["CNY"].change == Decimal("-30")
    assert totals["CNY"].closing == Decimal("970")
    months = [(row.month, row.change, row.closing) for row in result.months]
    assert months == [
        ("2026-03", Decimal("-10"), Decimal("990")),
        ("2026-04", Decimal("-20"), Decimal("970")),
    ]


def test_mismatches_lists_different_budget_vectors(tmp_path: Path) -> None:
    ledger = """\
option "operating_currency" "CNY"
2026-01-01 open Assets:A CNY
2026-01-01 open Assets:B CNY
2026-01-01 open Equity:Init CNY

2026-02-28 * "期初"
  Assets:A 700 CNY
  Equity:Init -700 CNY

2026-03-10 * "转移"
  Assets:A -100 CNY
    fund: "生活费 100"
  Assets:B 100 CNY
    fund: "储蓄 100"
"""
    (tmp_path / "main.bean").write_text(textwrap.dedent(ledger), encoding="utf-8")
    (tmp_path / "config.yml").write_text(
        CONFIG.replace(
            """  opening:
    Assets:Bank:
      CNY:
        生活费: '1000'
""",
            """  opening:
    Assets:A:
      CNY:
        生活费: '700'
""",
        ),
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")
    config = tmp_path / "config.yml"

    result = query_mismatches(config, from_text="2026-03", to_text="2026-03")

    assert not isinstance(result, Analysis)
    assert len(result.rows) == 1
    row = result.rows[0]
    assert [(item.name, item.amount) for item in row.from_slices] == [
        ("生活费", Decimal("100"))
    ]
    assert [(item.name, item.amount) for item in row.to_slices] == [
        ("储蓄", Decimal("100"))
    ]
    assert query_mismatches(
        config, from_text="2026-03", to_text="2026-03", account="Assets:B"
    ).rows
    assert not query_mismatches(
        config, from_text="2026-03", to_text="2026-03", account="Assets:C"
    ).rows


SECURITIES_LEDGER = """\
option "operating_currency" "CNY"
2026-01-01 open Assets:Cash CNY
2026-01-01 open Assets:Sec SEC_159915
2026-01-01 open Expenses:Fee CNY
2026-01-01 open Income:Invest CNY
2026-01-01 open Equity:Init CNY

2026-02-28 * "期初"
  Assets:Cash 1000 CNY
  Equity:Init -1000 CNY

2026-03-10 * "买入第一批"
  Assets:Sec 100 SEC_159915 {3.00 CNY}
    fund: "投资"
  Assets:Cash -300.10 CNY
    fund: "投资"
  Expenses:Fee 0.10 CNY
    budget: "投资费用"

2026-03-20 * "买入第二批"
  Assets:Sec 100 SEC_159915 {4.00 CNY}
    fund: "投资"
  Assets:Cash -400.10 CNY
    fund: "投资"
  Expenses:Fee 0.10 CNY
    budget: "投资费用"

2026-04-01 * "卖出第一批"
  Assets:Sec -100 SEC_159915 {3.00 CNY, 2026-03-10} @ 4.00 CNY
    fund: "投资"
  Assets:Cash 399.90 CNY
    fund: "投资"
  Expenses:Fee 0.10 CNY
    budget: "投资费用"
  Income:Invest
    budget: "投资"
"""

SECURITIES_CONFIG = """\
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


def test_securities_query_lists_lots_and_realized(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(SECURITIES_LEDGER), encoding="utf-8"
    )
    (tmp_path / "config.yml").write_text(SECURITIES_CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")

    result = query_securities(
        tmp_path / "config.yml",
        from_text="2026-03",
        to_text="2026-04",
        symbol="SEC_159915",
    )

    assert not isinstance(result, Analysis)
    kinds = [row.kind for row in result.events]
    assert kinds == ["buy", "buy", "sell"]
    # 卖出第一批后只剩第二批 100 份、成本 400。
    remaining = [(row.quantity, row.cost_total) for row in result.remaining]
    assert remaining == [(Decimal("100"), Decimal("400.00"))]
    realized = [(row.amount, row.fee) for row in result.realized]
    assert realized == [(Decimal("100.00"), Decimal("0.10"))]
    assert result.total_fee == Decimal("0.30")


def test_securities_query_symbol_filter_and_pending(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(SECURITIES_LEDGER), encoding="utf-8"
    )
    (tmp_path / "config.yml").write_text(SECURITIES_CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")

    empty = query_securities(
        tmp_path / "config.yml",
        from_text="2026-03",
        to_text="2026-04",
        symbol="SEC_000000",
    )
    assert not isinstance(empty, Analysis)
    assert empty.events == ()

    ledger = (tmp_path / "main.bean").read_text(encoding="utf-8")
    ledger = ledger.replace(
        '2026-03-10 * "买入第一批"\n',
        '2026-03-10 * "买入第一批"\n  fund: "投资"\n',
    )
    (tmp_path / "main.bean").write_text(ledger, encoding="utf-8")
    pending = query_securities(
        tmp_path / "config.yml", from_text="2026-03", to_text="2026-04"
    )
    assert isinstance(pending, Analysis)
    assert pending.status == "pending"


FLOW_LEDGER = """\
option "operating_currency" "CNY"
2026-01-01 open Assets:Bank CNY
2026-01-01 open Assets:Wallet CNY
2026-01-01 open Assets:Fund:One CNY
2026-01-01 open Equity:Init CNY

2026-02-28 * "期初"
  Assets:Bank 1000 CNY
  Assets:Wallet 500 CNY
  Equity:Init -1500 CNY

2026-03-10 * "银行" "转入余额宝"
  Assets:Bank -200 CNY
    fund: "投资"
  Assets:Wallet 200 CNY
    fund: "投资"

2026-03-11 * "蚂蚁财富" "买入基金"
  Assets:Fund:One 100 CNY
    fund: "投资"
  Assets:Wallet -100 CNY
    fund: "投资"
"""

FLOW_CONFIG = """\
ledger:
  path: main.bean
  cutover: '2026-03-01'
  accounts:
    Assets:Fund:One:
      kind: flow
      fund: 投资
  opening:
    Assets:Bank:
      CNY:
        投资: '1000'
    Assets:Wallet:
      CNY:
        投资: '500'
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


def _write_flow_case(tmp_path: Path) -> Path:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(FLOW_LEDGER), encoding="utf-8"
    )
    (tmp_path / "config.yml").write_text(FLOW_CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(
        "periods:\n  '2026-03': {}\n", encoding="utf-8"
    )
    return tmp_path / "config.yml"


def test_subject_flow_query_shows_flow_book_destination(tmp_path: Path) -> None:
    config = _write_flow_case(tmp_path)

    result = query_flow(config, "2026-03", "2026-03", subject="投资")

    assert not isinstance(result, Analysis)
    flow_rows = [row for row in result.changes if row.kind == "flow_book"]
    assert len(flow_rows) == 1
    row = flow_rows[0]
    assert row.account == "Assets:Fund:One"
    assert row.amount == Decimal("100")
    assert row.description.startswith("申购")
    # 现金腿也要在：余额宝扣 100。
    cash_rows = [
        item
        for item in result.changes
        if item.account == "Assets:Wallet" and item.amount == Decimal("-100")
    ]
    assert cash_rows
    # 期末包含流水账户账面。
    closing = {item.account: item for item in result.closing}
    assert closing["Assets:Fund:One"].kind == "flow_book"
    assert closing["Assets:Fund:One"].balance == Decimal("100")

    payload = result_to_dict(result)
    assert any(item["kind"] == "flow_book" for item in payload["changes"])


def test_snapshot_includes_flow_book_rows(tmp_path: Path) -> None:
    config = _write_flow_case(tmp_path)

    result = query_snapshot(config, "2026-03-31")

    assert not isinstance(result, Analysis)
    by_account = {row.account: row for row in result.rows}
    assert by_account["Assets:Fund:One"].kind == "flow"
    assert by_account["Assets:Fund:One"].amount == Decimal("100")
    assert by_account["Assets:Fund:One"].payable is False
    subject = {row.subject: row for row in result.subjects}["投资"]
    assert subject.payable == Decimal("1400")
    assert subject.non_payable == Decimal("100")


def test_balance_includes_flow_books(tmp_path: Path) -> None:
    config = _write_flow_case(tmp_path)

    result = query_balance(config, "投资", from_text="2026-03", to_text="2026-03")

    assert not isinstance(result, Analysis)
    assert result.includes_flow_books is True
    totals = {row.currency: row for row in result.totals}
    assert totals["CNY"].opening == Decimal("1500")
    assert totals["CNY"].closing == Decimal("1500")
    fund = next(row for row in result.accounts if row.account == "Assets:Fund:One")
    assert fund.kind == "flow_book"
    assert fund.amount == Decimal("100")
