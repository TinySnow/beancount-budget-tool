"""tracking 专题金额：分项、默认金额、上限和重叠。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.engine import compute
from budget_tool.export import report_document
from budget_tool.report import render

CONFIG = """\
ledger:
  path: main.bean
  cutover: '2026-10-01'
  opening:
    Assets:Wallet:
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

BUDGET = "periods:\n  '2026-10': {}\n"


def _write_case(tmp_path: Path, tracking: str, amount: str = "437.2") -> Path:
    (tmp_path / "main.bean").write_text(
        textwrap.dedent(
            f"""\
            option "operating_currency" "CNY"
            2026-09-01 open Assets:Wallet CNY
            2026-09-01 open Expenses:Rent CNY
            2026-09-01 open Equity:Init CNY

            2026-09-30 * "期初"
              Assets:Wallet 1000 CNY
              Equity:Init -1000 CNY

            2026-10-15 * "魏建民" "三季度房租+水+电费"
              Expenses:Rent {amount} CNY
                tracking: "{tracking}"
              Assets:Wallet -{amount} CNY
                fund: "生活费"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")
    return tmp_path / "config.yml"


def _tracking(analysis) -> dict[str, Decimal]:
    return {row.name: row.amount for row in analysis.tracking}


def test_explicit_tracking_amounts_are_used(tmp_path: Path) -> None:
    analysis = compute(
        _write_case(tmp_path, "房租400，水电气费37.2"), "2026-10"
    )

    assert analysis.status == "certified"
    assert _tracking(analysis) == {
        "房租": Decimal("400"),
        "水电气费": Decimal("37.2"),
    }
    # 追踪专题不影响消费类别或用途余额。
    assert sum((row.amount for row in analysis.expenses), Decimal("0")) == Decimal("437.2")


def test_tracking_name_without_amount_uses_full_posting(tmp_path: Path) -> None:
    analysis = compute(
        _write_case(tmp_path, "房租，水电气费"), "2026-10"
    )

    assert _tracking(analysis) == {
        "房租": Decimal("437.2"),
        "水电气费": Decimal("437.2"),
    }


def test_tracking_mixed_explicit_and_default(tmp_path: Path) -> None:
    analysis = compute(
        _write_case(tmp_path, "房租，水电气费 37.2"), "2026-10"
    )

    assert _tracking(analysis) == {
        "房租": Decimal("437.2"),
        "水电气费": Decimal("37.2"),
    }


def test_tracking_amounts_may_overlap_and_sum_over_posting(tmp_path: Path) -> None:
    analysis = compute(
        _write_case(tmp_path, "房租 400，水电气费 400"), "2026-10"
    )

    assert analysis.status == "certified"
    assert _tracking(analysis) == {
        "房租": Decimal("400"),
        "水电气费": Decimal("400"),
    }


def test_tracking_amount_over_posting_is_pending(tmp_path: Path) -> None:
    analysis = compute(_write_case(tmp_path, "房租 500"), "2026-10")

    assert analysis.status == "pending"
    assert analysis.issues[0].code == "TRACKING_INVALID"
    assert "大于分录金额" in analysis.issues[0].problem
    assert analysis.balances == ()


def test_tracking_refund_follows_posting_sign(tmp_path: Path) -> None:
    analysis = compute(
        _write_case(tmp_path, "房租 400，水电气费", amount="-437.2"), "2026-10"
    )

    assert analysis.status == "certified"
    assert _tracking(analysis) == {
        "房租": Decimal("-400"),
        "水电气费": Decimal("-437.2"),
    }


def test_tracking_amounts_flow_to_report_and_export(tmp_path: Path) -> None:
    analysis = compute(
        _write_case(tmp_path, "房租400，水电气费37.2"), "2026-10"
    )

    text = render(analysis)
    assert "房租" in text
    assert "400" in text
    assert "水电气费" in text
    assert "37.2" in text

    document = report_document(analysis)
    assert {
        (row["name"], row["net"]): row["net"]
        for row in document["tracking"]
    } == {
        ("房租", "400"): "400",
        ("水电气费", "37.2"): "37.2",
    }
