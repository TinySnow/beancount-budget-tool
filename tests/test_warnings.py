"""报告警告：负余额四段式建议、限额超支建议和导出。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.engine import compute
from budget_tool.export import report_document
from budget_tool.report import render
from budget_tool.warnings import build_advice

def _write_case(tmp_path: Path, ledger: str, budget: str) -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(ledger), encoding="utf-8")
    (tmp_path / "config.yml").write_text(
        textwrap.dedent(
            """\
            ledger:
              path: main.bean
              cutover: '2026-10-01'
              opening:
                Assets:Bank:Daily:
                  CNY:
                    自由资金: '100'
                    储蓄: '500'
                    电子产品: '200'
            budgets: budget.yml
            defaults:
              income_purpose: 自由资金
              expense_purpose: 待支出资金
              expense_category: 生活开销
              income_category: 已收入资金
            cycle:
              mode: month
            report:
              currency: CNY
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "budget.yml").write_text(textwrap.dedent(budget), encoding="utf-8")
    return tmp_path / "config.yml"


NEGATIVE_LEDGER = """\
option "operating_currency" "CNY"
2026-09-01 open Assets:Bank:Daily CNY
2026-09-01 open Expenses:Consume CNY
2026-09-01 open Equity:Init CNY

2026-09-30 * "期初"
  Assets:Bank:Daily 800 CNY
  Equity:Init -800 CNY

2026-10-09 * "消费" "超出自由资金"
  Expenses:Consume 700 CNY
    budget: "生活开销"
  Assets:Bank:Daily -700 CNY
    fund: "自由资金"
"""

NEGATIVE_BUDGET = """\
periods:
  '2026-10': {}
"""


def test_negative_balance_warning_is_certified_with_advice(tmp_path: Path) -> None:
    analysis = compute(_write_case(tmp_path, NEGATIVE_LEDGER, NEGATIVE_BUDGET), "2026-10")

    assert analysis.status == "certified"
    assert len(analysis.warnings) == 1
    warning = analysis.warnings[0]
    assert warning.subject == "自由资金"
    assert warning.before == Decimal("100")
    assert warning.after == Decimal("-600")
    assert warning.gap == Decimal("600")
    sources = dict(warning.same_account)
    assert sources == {"储蓄": Decimal("500"), "电子产品": Decimal("200")}

    advice = build_advice(analysis)
    assert len(advice) == 1
    text = "\n".join(advice[0].lines)
    for label in ("问题：", "证据：", "怎么改", "改完预期", "可粘贴片段"):
        assert label in text
    assert "储蓄 500.00" in text
    assert "电子产品 100.00" in text
    assert "budget-order" in text

    report = render(analysis)
    assert "【警告】" in report
    assert "负余额：Assets:Bank:Daily / 自由资金 / CNY" in report
    assert "可粘贴片段（方案 A）" in report

    document = report_document(analysis)
    assert document["warnings"]
    assert document["warnings"][0]["kind"] == "balance"


def test_limit_overspend_warning_has_fix(tmp_path: Path) -> None:
    ledger = """\
option "operating_currency" "CNY"
2026-09-01 open Assets:Bank:Daily CNY
2026-09-01 open Expenses:Consume CNY
2026-09-01 open Equity:Init CNY

2026-09-30 * "期初"
  Assets:Bank:Daily 800 CNY
  Equity:Init -800 CNY

2026-10-05 * "超市"
  Expenses:Consume 150 CNY
    budget: "生活开销"
  Assets:Bank:Daily -150 CNY
    fund: "待支出资金"
"""
    budget = """\
periods:
  '2026-10-01':
    expense_targets:
      生活开销: '100'
"""
    analysis = compute(_write_case(tmp_path, ledger, budget), "2026-10")

    assert analysis.status == "certified"
    advice = build_advice(analysis)
    limit_items = [item for item in advice if item.kind == "limit"]
    assert limit_items
    text = "\n".join(limit_items[0].lines)
    assert "限额超支" in limit_items[0].title
    assert "超支 50.00" in text
    assert "expense_targets.生活开销" in text


