"""本金保全型资产转换：自动扣款、合同和到期退回。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.engine import compute

CONFIG = """\
ledger:
  path: main.bean
  cutover: '2026-03-01'
  accounts:
    Assets:Cash:
      kind: balance
      payable: false
      fund: 投资
      auto_draw: [投资, 额外储蓄]
    Assets:Sec:
      kind: securities
      fund: 投资
  conversions:
    - symbols: [SEC_131810]
      match: [agreementNumber]
      fee_fund: 投资
      interest_fund: 投资
  opening:
    Assets:Cash:
      CNY:
        投资: '67390.95'
        额外储蓄: '3000'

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

BUDGET = "periods:\n  '2026-03': {}\n"


def _write(tmp_path: Path) -> Path:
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
              Assets:Cash 70390.95 CNY
              Equity:Init -70390.95 CNY

            2026-03-10 * "逆回购买入"
              agreementNumber: "C1"
              Assets:Sec 700 SEC_131810 {100 CNY}
              Assets:Cash -70000.70 CNY
              Expenses:Fee 0.70 CNY

            2026-03-13 * "逆回购到期"
              agreementNumber: "C1"
              Assets:Sec -700 SEC_131810 {100 CNY, 2026-03-10}
              Assets:Cash 70001.79 CNY
              Income:Interest -1.79 CNY
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")
    return tmp_path / "config.yml"


def test_conversion_auto_draw_and_preserve_principal(tmp_path: Path) -> None:
    analysis = compute(_write(tmp_path), "2026-03")

    assert analysis.status == "certified"
    balances = {
        (row.account, row.subject): row.amount for row in analysis.balances
    }
    assert balances[("Assets:Cash", "投资")] == Decimal("67392.04")
    assert balances[("Assets:Cash", "额外储蓄")] == Decimal("3000.00")
    assert analysis.securities == ()
    assert any(
        event.kind == "income" and event.amount == Decimal("1.79")
        for event in analysis.events
    )

    from budget_tool.query import QueryFlowResult, query_flow

    result = query_flow(_write(tmp_path), "2026-03", "2026-03", subject="投资")
    assert isinstance(result, QueryFlowResult)
    assert sum(row.balance for row in result.closing) == Decimal("67392.04")
