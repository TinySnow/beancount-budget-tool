"""报告分区和下钻来源。"""

import textwrap
from pathlib import Path

from budget_tool.engine import compute
from budget_tool.report import render


def test_report_has_flow_events_with_ledger_source(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Bank CNY
            2026-01-01 open Equity:Init CNY
            2026-01-01 open Expenses:Food CNY
            2026-01-01 open Income:Salary CNY

            2026-02-28 * "期初"
              Assets:Bank 1000 CNY
              Equity:Init -1000 CNY

            2026-03-10 * "午饭"
              Expenses:Food 30 CNY
              Assets:Bank -30 CNY

            2026-03-11 * "工资"
              Assets:Bank 500 CNY
              Income:Salary -500 CNY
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

    text = render(compute(tmp_path / "config.yml", "2026-03"))

    assert "【总览】" in text
    assert "收支净额（CNY）" in text
    assert "【本期流量汇总】" in text
    assert "【本期流量】" in text
    assert "【本期收入（自然月）】" in text
    assert "500.00" in text
    assert "【警告】" in text
    assert "main.bean:" in text
    assert "（无）" in text


def test_purpose_summary_splits_payable_and_nonpayable(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Bank CNY
            2026-01-01 open Assets:Save CNY
            2026-01-01 open Equity:Init CNY

            2026-02-28 * "期初"
              Assets:Bank 1000 CNY
              Assets:Save 500 CNY
              Equity:Init -1500 CNY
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
    Assets:Save:
      payable: false
      fund: 投资
  opening:
    Assets:Bank:
      CNY:
        生活费: '1000'
    Assets:Save:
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
""",
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text("periods:\n  '2026-03': {}\n", encoding="utf-8")

    text = render(compute(tmp_path / "config.yml", "2026-03"))

    assert "可支付现金" in text
    assert "不可支付资产" in text
    # 生活费全部可支付；投资在不可支付账户里，只计入“其他”。
    assert "1000.00" in text
    assert "500.00" in text
