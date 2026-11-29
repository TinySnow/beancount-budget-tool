"""JSON 导出和对比的基础测试。"""

import textwrap
from pathlib import Path

from budget_tool.engine import compute
from budget_tool.export import analysis_to_dict


def test_export_has_stable_core_fields(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            """\
            option "operating_currency" "CNY"
            2026-01-01 open Assets:Bank CNY
            2026-01-01 open Equity:Init CNY

            2026-02-28 * "期初"
              Assets:Bank 1000 CNY
              Equity:Init -1000 CNY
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
cycle:
  mode: month
report:
  currency: CNY
""",
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text("periods:\n  '2026-03': {}\n", encoding="utf-8")

    analysis = compute(tmp_path / "config.yml", "2026-03")
    data = analysis_to_dict(analysis)

    assert data["status"] == "certified"
    assert data["month"] == "2026-03"
    assert data["currency"] == "CNY"
    assert data["purpose_balances"] == [
        {"subject": "生活费", "currency": "CNY", "amount": "1000"}
    ]
    assert data["issues"] == []
