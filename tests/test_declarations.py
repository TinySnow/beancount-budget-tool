"""特殊账户族里的新账户必须先声明。"""

import textwrap
from pathlib import Path

from budget_tool.engine import compute

CONFIG = """\
ledger:
  path: main.bean
  cutover: '2026-03-01'
  accounts:
    Assets:Invest:Fund:A:
      kind: flow
      fund: 投资
  opening:
    Assets:Bank:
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


def test_new_account_in_special_family_requires_declaration(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Bank CNY
            2026-01-01 open Assets:Invest:Fund:A CNY
            2026-01-01 open Assets:Invest:Fund:B CNY
            2026-01-01 open Equity:Init CNY

            2026-02-28 * "期初"
              Assets:Bank 1000 CNY
              Equity:Init -1000 CNY

            2026-03-10 * "买入 B"
              Assets:Invest:Fund:B 100 CNY
                fund: "投资"
              Assets:Bank -100 CNY
                fund: "投资"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text("periods:\n  '2026-03': {}\n", encoding="utf-8")

    analysis = compute(tmp_path / "config.yml", "2026-03")

    assert analysis.status == "pending"
    assert analysis.issues[0].code == "ACCOUNT_DECLARATION_MISSING"
    assert "Assets:Invest:Fund:B" in analysis.issues[0].problem
