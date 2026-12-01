"""查询流水的基础行为。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.query import QueryFlowResult, query_flow, render_flow_text


def _write_case(tmp_path: Path) -> Path:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Bank CNY
            2026-01-01 open Assets:Wallet CNY
            2026-01-01 open Equity:Init CNY
            2026-01-01 open Expenses:Food CNY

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
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(
        """\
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
""",
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text("periods:\n  '2026-03': {}\n", encoding="utf-8")
    return tmp_path / "config.yml"


def test_query_flow_subject_across_accounts(tmp_path: Path) -> None:
    result = query_flow(
        _write_case(tmp_path),
        "2026-03",
        "2026-03",
        subject="生活费",
    )

    assert isinstance(result, QueryFlowResult)
    assert sum(row.balance for row in result.opening) == Decimal("1000")
    assert len(result.changes) == 3
    assert sum(row.balance for row in result.closing) == Decimal("990")
    assert result.changes[0].date.isoformat() == "2026-03-10"
    assert result.changes[-1].date.isoformat() == "2026-03-05"
    assert any("Assets:Bank" in row.account for row in result.changes)
    assert "main.bean:" in result.changes[0].source
    assert "【期初】" in render_flow_text(result)


def test_query_flow_can_sort_ascending(tmp_path: Path) -> None:
    result = query_flow(
        _write_case(tmp_path),
        "2026-03",
        "2026-03",
        subject="生活费",
        order="asc",
    )

    assert isinstance(result, QueryFlowResult)
    assert result.order == "asc"
    assert result.changes[0].date.isoformat() == "2026-03-05"


def test_query_flow_can_filter_account(tmp_path: Path) -> None:
    result = query_flow(
        _write_case(tmp_path),
        "2026-03",
        "2026-03",
        subject="生活费",
        account="Assets:Bank",
    )

    assert isinstance(result, QueryFlowResult)
    assert len(result.changes) == 1
    assert result.changes[0].amount == Decimal("-100")
    assert result.closing[0].balance == Decimal("900")


def test_query_flow_works_as_pending_diagnostic(tmp_path: Path, capsys) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Bank CNY
            2026-01-01 open Assets:Wallet CNY
            2026-01-01 open Equity:Init CNY

            2026-02-28 * "期初"
              Assets:Bank 100 CNY
              Equity:Init -100 CNY

            2026-03-10 * "转出超过余额"
              Assets:Bank -150 CNY
                fund: "生活费"
              Assets:Wallet 150 CNY
                fund: "生活费"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(
        """\
ledger:
  path: main.bean
  cutover: '2026-03-01'
  opening:
    Assets:Bank:
      CNY:
        生活费: '100'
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
""",
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text("periods:\n  '2026-03': {}\n", encoding="utf-8")

    from budget_tool.query import run_flow_query

    code = run_flow_query(
        tmp_path / "config.yml",
        "2026-03",
        "2026-03",
        subject="生活费",
        account=None,
        currency="CNY",
        output_format="text",
    )

    out = capsys.readouterr().out
    assert code == 1
    assert "VOLUNTARY_NEGATIVE" in out
    assert "待审诊断" in out
    assert "期初" in out


def test_query_flow_accepts_exact_dates(tmp_path: Path) -> None:
    result = query_flow(
        _write_case(tmp_path),
        "2026-03-06",
        "2026-03-10",
        subject="生活费",
        account="Assets:Wallet",
    )

    assert isinstance(result, QueryFlowResult)
    assert result.start.isoformat() == "2026-03-06"
    assert result.end.isoformat() == "2026-03-10"
    assert result.opening[0].balance == Decimal("100")
    assert len(result.changes) == 1
    assert result.changes[0].amount == Decimal("-10")


def test_query_flow_for_flow_account(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Cash CNY
            2026-01-01 open Assets:Fund CNY
            2026-01-01 open Equity:Init CNY

            2026-02-28 * "期初"
              Assets:Cash 1000 CNY
              Equity:Init -1000 CNY

            2026-03-10 * "申购"
              Assets:Fund 100 CNY
                fund: "投资"
              Assets:Cash -100 CNY
                fund: "投资"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(
        """\
ledger:
  path: main.bean
  cutover: '2026-03-01'
  accounts:
    Assets:Fund:
      kind: flow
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
  income_category: 自由资金
cycle:
  mode: month
report:
  currency: CNY
""",
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text("periods:\n  '2026-03': {}\n", encoding="utf-8")

    result = query_flow(
        tmp_path / "config.yml",
        "2026-03",
        "2026-03",
        subject="投资",
        account="Assets:Fund",
    )

    assert isinstance(result, QueryFlowResult)
    assert len(result.changes) == 1
    assert result.changes[0].amount == Decimal("100")
    assert result.closing[0].balance == Decimal("100")
