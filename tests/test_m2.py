"""里程碑 2：期初、消费、退款、多切片和默认值。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.engine import compute
from config_util import new_config
from budget_tool.report import render

BASE_CONFIG = """\
ledger: main.bean
budgets: budget.yml
cutover: '2026-10-01'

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

BASE_BUDGET = """\
periods:
  '2026-10': {}
"""


def _write_case(
    tmp_path: Path,
    ledger: str,
    *,
    config: str = BASE_CONFIG,
    budget: str = BASE_BUDGET,
    opening: str = "",
) -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(ledger), encoding="utf-8")
    if opening:
        config = config.replace(
            "\ncycle:\n",
            "\nopening:\n" + textwrap.indent(opening, "  ") + "\ncycle:\n",
        )
    (tmp_path / "config.yml").write_text(new_config(config), encoding="utf-8")
    (tmp_path / "budget.yml").write_text(budget, encoding="utf-8")
    return tmp_path / "config.yml"


def _balances(analysis) -> dict[tuple[str, str], Decimal]:
    return {(row.account, row.subject): row.amount for row in analysis.balances}


def test_example_02_transfer_between_accounts(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2025-01-01 open Assets:Bank:Daily CNY
        2025-01-01 open Assets:Bank:Savings CNY
        2025-01-01 open Equity:Init CNY

        2025-12-31 * "期初"
          Assets:Bank:Daily 5000 CNY
          Equity:Init -5000 CNY

        2026-10-09 * "银行" "首次划入储蓄"
          Assets:Bank:Daily -700 CNY
            fund: "自由资金"
          Assets:Bank:Savings 700 CNY
            fund: "储蓄"
        """,
        opening="""\
        Assets:Bank:Daily:
          CNY:
            自由资金: '3000'
            生活费: '2000'
        """,
    )

    analysis = compute(config, "2026-10")

    assert analysis.status == "certified"
    assert _balances(analysis) == {
        ("Assets:Bank:Daily", "自由资金"): Decimal("2300"),
        ("Assets:Bank:Daily", "生活费"): Decimal("2000"),
        ("Assets:Bank:Savings", "储蓄"): Decimal("700"),
    }
    text = render(analysis)
    assert "【用途汇总】" in text
    assert "2300.00" in text


def test_example_03_expense_and_tracking(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2025-01-01 open Assets:Bank:Savings CNY
        2025-01-01 open Expenses:Daily:交通 CNY
        2025-01-01 open Equity:Init CNY

        2025-12-31 * "期初"
          Assets:Bank:Savings 700 CNY
          Equity:Init -700 CNY

        2026-10-09 * "消费" "交通"
          Expenses:Daily:交通 700 CNY
            budget: "交通费用"
            tracking: "第一次旅行"
          Assets:Bank:Savings -700 CNY
        """,
        opening="""\
        Assets:Bank:Savings:
          CNY:
            待支出资金: '700'
        """,
    )

    analysis = compute(config, "2026-10")

    assert analysis.status == "certified"
    assert _balances(analysis) == {}
    assert {(row.subject, row.amount) for row in analysis.expenses} == {
        ("交通费用", Decimal("700"))
    }
    assert {(row.name, row.amount) for row in analysis.tracking} == {
        ("第一次旅行", Decimal("700"))
    }


def test_example_08_refund(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2025-01-01 open Assets:Bank:C CNY
        2025-01-01 open Expenses:Daily:家电 CNY
        2025-01-01 open Equity:Init CNY

        2025-12-31 * "期初"
          Assets:Bank:C 800 CNY
          Equity:Init -800 CNY

        2026-10-09 * "消费" "家电"
          Expenses:Daily:家电 800 CNY
            budget: "家电"
            tracking: "大额支出"
          Assets:Bank:C -800 CNY
            fund: "家电"

        2026-10-09 * "退款" "家电"
          Expenses:Daily:家电 -760 CNY
            budget: "家电"
            tracking: "大额支出"
          Assets:Bank:C 760 CNY
            fund: "家电"
        """,
        opening="""\
        Assets:Bank:C:
          CNY:
            家电: '800'
        """,
    )

    analysis = compute(config, "2026-10")

    assert analysis.status == "certified"
    assert _balances(analysis) == {("Assets:Bank:C", "家电"): Decimal("760")}
    assert {(row.subject, row.amount) for row in analysis.expenses} == {
        ("家电", Decimal("40"))
    }
    assert {(row.name, row.amount) for row in analysis.tracking} == {
        ("大额支出", Decimal("40"))
    }


def test_example_15_defaults_without_tags(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2025-09-01 open Assets:Bank:Daily CNY
        2025-09-01 open Expenses:Consume:生活 CNY
        2025-09-01 open Income:Salary CNY

        2025-09-10 * "雇主" "工资"
          Assets:Bank:Daily 8000 CNY
          Income:Salary -8000 CNY

        2025-09-12 * "超市"
          Expenses:Consume:生活 50 CNY
          Assets:Bank:Daily -50 CNY
        """,
        config=BASE_CONFIG.replace("2026-10-01", "2025-09-01").replace(
            "income_category: 已收入资金", "income_category: 自由资金"
        ).replace("expense_purpose: 待支出资金", "expense_purpose: 生活费"),
        budget="""\
        periods:
          '2025-09': {}
        """,
    )

    analysis = compute(config, "2025-09")

    assert analysis.status == "certified"
    assert _balances(analysis) == {
        ("Assets:Bank:Daily", "自由资金"): Decimal("8000"),
        ("Assets:Bank:Daily", "生活费"): Decimal("-50"),
    }
    assert analysis.income_default == Decimal("8000")
    assert analysis.expense_default == Decimal("50")


def test_example_16_opening_and_month_key_only(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2025-01-01 open Assets:Bank:Daily CNY
        2025-01-01 open Expenses:Consume:生活 CNY
        2025-01-01 open Equity:Init CNY

        2025-12-31 * "期初"
          Assets:Bank:Daily 4200 CNY
          Equity:Init -4200 CNY

        2026-01-10 * "超市"
          Expenses:Consume:生活 200 CNY
            budget: "生活开销"
          Assets:Bank:Daily -200 CNY
            fund: "生活费"
        """,
        config=BASE_CONFIG.replace("2026-10-01", "2026-01-01").replace(
            "expense_purpose: 待支出资金", "expense_purpose: 生活费"
        ),
        budget="""\
        periods:
          '2026-01': {}
        """,
        opening="""\
        Assets:Bank:Daily:
          CNY:
            自由资金: '3000'
            生活费: '1200'
        """,
    )

    analysis = compute(config, "2026-01")

    assert analysis.status == "certified"
    assert _balances(analysis) == {
        ("Assets:Bank:Daily", "自由资金"): Decimal("3000"),
        ("Assets:Bank:Daily", "生活费"): Decimal("1000"),
    }


def test_compact_multi_slice_salary(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-10-01 open Assets:Bank:Daily CNY
        2026-10-01 open Income:Salary CNY

        2026-10-08 * "雇主" "工资"
          Assets:Bank:Daily 5000 CNY
            fund: "投资1000，生活费4000"
          Income:Salary -5000 CNY
        """,
    )

    analysis = compute(config, "2026-10")

    assert analysis.status == "certified"
    assert _balances(analysis) == {
        ("Assets:Bank:Daily", "投资"): Decimal("1000"),
        ("Assets:Bank:Daily", "生活费"): Decimal("4000"),
    }


def test_transfer_vector_mismatch_is_recorded(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2025-01-01 open Assets:Bank:A CNY
        2025-01-01 open Assets:Bank:B CNY
        2025-01-01 open Equity:Init CNY

        2025-12-31 * "期初"
          Assets:Bank:A 700 CNY
          Equity:Init -700 CNY

        2026-10-09 * "转移"
          Assets:Bank:A -700 CNY
            fund: "储蓄100，电子产品600"
          Assets:Bank:B 700 CNY
            fund: "储蓄200，电子产品500"
        """,
        opening="""\
        Assets:Bank:A:
          CNY:
            储蓄: '100'
            电子产品: '600'
        """,
    )

    analysis = compute(config, "2026-10")

    assert analysis.status == "certified"
    assert len(analysis.transfer_mismatches) == 1
    mismatch = analysis.transfer_mismatches[0]
    assert mismatch.from_account == "Assets:Bank:A"
    assert mismatch.to_account == "Assets:Bank:B"
    assert [(item.name, item.amount) for item in mismatch.from_slices] == [
        ("储蓄", Decimal("100")),
        ("电子产品", Decimal("600")),
    ]
    assert [(item.name, item.amount) for item in mismatch.to_slices] == [
        ("储蓄", Decimal("200")),
        ("电子产品", Decimal("500")),
    ]


def test_opening_mismatch_is_pending(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2025-01-01 open Assets:Bank:Daily CNY
        2025-01-01 open Equity:Init CNY

        2025-12-31 * "期初"
          Assets:Bank:Daily 4200 CNY
          Equity:Init -4200 CNY
        """,
        opening="""\
        Assets:Bank:Daily:
          CNY:
            自由资金: '3000'
            生活费: '1000'
        """,
    )

    analysis = compute(config, "2026-10")

    assert analysis.status == "pending"
    assert analysis.issues[0].code == "OPENING_MISMATCH"


def test_opening_template_lists_actual_balances(tmp_path: Path) -> None:
    from budget_tool.opening import render_opening_template

    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2025-01-01 open Assets:Bank:Daily CNY
        2025-01-01 open Equity:Init CNY

        2025-12-31 * "期初"
          Assets:Bank:Daily 5000 CNY
          Equity:Init -5000 CNY
        """,
    )

    text = render_opening_template(config)

    assert "opening:" in text
    assert "Assets:Bank:Daily:" in text
    assert "# 实际余额 5000" in text
