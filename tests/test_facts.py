"""预算事实投影层：所有交易形态的统计口径都来自同一处分录投影。"""

import textwrap
from decimal import Decimal
from pathlib import Path

from budget_tool.engine import compute

CONFIG = """\
ledger:
  path: main.bean
  cutover: '2026-03-01'
  accounts:
    Assets:Fund:One:
      kind: flow
      fund: 投资
    Assets:Sec:
      kind: securities
      fund: 投资
  opening:
    Assets:Bank:
      CNY:
        生活费: '2000'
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


def _write_case(tmp_path: Path, ledger: str) -> Path:
    (tmp_path / "main.bean").write_text(textwrap.dedent(ledger), encoding="utf-8")
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")
    return tmp_path / "config.yml"


def _income_total(analysis) -> Decimal:
    return sum(
        (event.amount for event in analysis.events if event.kind == "income"),
        Decimal("0"),
    )


def test_income_liability_records_income_and_borrowed(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-01-01 open Assets:Bank CNY
        2026-01-01 open Liabilities:Payable CNY
        2026-01-01 open Income:Work CNY
        2026-01-01 open Equity:Init CNY

        2026-02-28 * "期初"
          Assets:Bank 2000 CNY
          Equity:Init -2000 CNY

        2026-03-15 * "单位" "差旅报销"
          Assets:Bank 520 CNY
            fund: "生活费"
          Liabilities:Payable -260 CNY
            budget: "同事差旅费"
          Income:Work -260 CNY
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    assert _income_total(analysis) == Decimal("260")
    assert analysis.debt_borrowed == Decimal("260")
    # 收入没写 budget，仍按默认收入类别归入，但不能漏进本期收入。
    assert analysis.income_default == Decimal("260")
    assert {(row.subject, row.amount) for row in analysis.debts} == {
        ("同事差旅费", Decimal("260"))
    }


def test_card_purchase_counts_as_borrowed_and_repaid(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-01-01 open Assets:Bank CNY
        2026-01-01 open Expenses:Food CNY
        2026-01-01 open Liabilities:Card CNY
        2026-01-01 open Equity:Init CNY

        2026-02-28 * "期初"
          Assets:Bank 2000 CNY
          Equity:Init -2000 CNY

        2026-03-01 * "商场" "刷卡"
          Expenses:Food 100 CNY
            budget: "生活开销"
          Liabilities:Card -100 CNY
            budget: "信用卡"

        2026-03-20 * "还款"
          Liabilities:Card 100 CNY
            budget: "信用卡"
          Assets:Bank -100 CNY
            fund: "生活费"
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    assert analysis.debt_borrowed == Decimal("100")
    assert analysis.debt_repaid == Decimal("100")
    assert analysis.debts == ()
    # 刷卡消费只计一次消费，不因负债腿重复。
    assert sum((row.amount for row in analysis.expenses), Decimal("0")) == Decimal("100")


def test_same_day_borrow_and_repay_is_not_netted(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-01-01 open Assets:Bank CNY
        2026-01-01 open Expenses:Food CNY
        2026-01-01 open Liabilities:Card CNY
        2026-01-01 open Equity:Init CNY

        2026-02-28 * "期初"
          Assets:Bank 2000 CNY
          Equity:Init -2000 CNY

        2026-03-01 * "刷卡"
          Expenses:Food 520 CNY
            budget: "生活开销"
          Liabilities:Card -520 CNY
            budget: "信用卡"

        2026-03-01 * "同日还清"
          Liabilities:Card 520 CNY
            budget: "信用卡"
          Assets:Bank -520 CNY
            fund: "生活费"
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.debt_borrowed == Decimal("520")
    assert analysis.debt_repaid == Decimal("520")
    assert analysis.debts == ()


def test_income_reversal_is_negative_income(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-01-01 open Assets:Bank CNY
        2026-01-01 open Income:Work CNY
        2026-01-01 open Equity:Init CNY

        2026-02-28 * "期初"
          Assets:Bank 2000 CNY
          Equity:Init -2000 CNY

        2026-03-02 * "单位" "退回差旅费"
          Income:Work 260 CNY
          Assets:Bank -260 CNY
            fund: "生活费"
        """,
    )

    analysis = compute(config, "2026-03")

    assert _income_total(analysis) == Decimal("-260")
    assert analysis.income_default == Decimal("-260")


def test_security_sell_gain_is_income(tmp_path: Path) -> None:
    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-01-01 open Assets:Bank CNY
        2026-01-01 open Assets:Sec SEC_159915
        2026-01-01 open Expenses:Fee CNY
        2026-01-01 open Income:Invest CNY
        2026-01-01 open Equity:Init CNY

        2026-02-28 * "期初"
          Assets:Bank 2000 CNY
          Equity:Init -2000 CNY

        2026-03-10 * "买入"
          Assets:Sec 100 SEC_159915 {3.00 CNY}
            fund: "生活费"
          Assets:Bank -300.10 CNY
            fund: "生活费"
          Expenses:Fee 0.10 CNY
            budget: "投资费用"

        2026-03-20 * "卖出"
          Assets:Sec -100 SEC_159915 {3.00 CNY, 2026-03-10} @ 4.00 CNY
            fund: "生活费"
          Assets:Bank 399.90 CNY
            fund: "生活费"
          Expenses:Fee 0.10 CNY
            budget: "投资费用"
          Income:Invest -100.00 CNY
            budget: "投资"
        """,
    )

    analysis = compute(config, "2026-03")

    assert analysis.status == "certified"
    # 已实现收益通过 Income 分录进入收入统计。
    assert _income_total(analysis) == Decimal("100")
    # 手续费只计一次，不因证券处理器和投影层重复。
    assert sum((row.amount for row in analysis.expenses), Decimal("0")) == Decimal("0.20")


def test_aggregates_match_ledger_postings_for_all_shapes(tmp_path: Path) -> None:
    """报告统计 = 账本分录按标签规则投影；覆盖所有已支持交易形态。"""

    from beancount import loader
    from beancount.core import data

    config = _write_case(
        tmp_path,
        """\
        option "operating_currency" "CNY"
        2026-01-01 open Assets:Bank CNY
        2026-01-01 open Assets:Fund:One CNY
        2026-01-01 open Assets:Sec SEC_159915
        2026-01-01 open Expenses:Food CNY
        2026-01-01 open Expenses:Fee CNY
        2026-01-01 open Liabilities:Card CNY
        2026-01-01 open Liabilities:Payable CNY
        2026-01-01 open Income:Work CNY
        2026-01-01 open Income:Invest CNY
        2026-01-01 open Equity:Init CNY

        2026-02-28 * "期初"
          Assets:Bank 2000 CNY
          Equity:Init -2000 CNY

        2026-03-02 * "工资"
          Assets:Bank 1000 CNY
            fund: "生活费"
          Income:Work -1000 CNY
            budget: "自由资金"

        2026-03-03 * "收入冲回"
          Income:Work 200 CNY
          Assets:Bank -200 CNY
            fund: "生活费"

        2026-03-04 * "差旅代收代付"
          Assets:Bank 520 CNY
            fund: "生活费"
          Liabilities:Payable -260 CNY
            budget: "同事差旅费"
          Income:Work -260 CNY

        2026-03-05 * "还差旅费"
          Liabilities:Payable 260 CNY
            budget: "同事差旅费"
          Assets:Bank -260 CNY
            fund: "生活费"

        2026-03-06 * "刷卡"
          Expenses:Food 100 CNY
            budget: "生活开销"
          Liabilities:Card -100 CNY
            budget: "信用卡"

        2026-03-07 * "还信用卡"
          Liabilities:Card 100 CNY
            budget: "信用卡"
          Assets:Bank -100 CNY
            fund: "生活费"

        2026-03-08 * "买基金"
          Assets:Fund:One 300 CNY
            fund: "生活费"
          Assets:Bank -300 CNY
            fund: "生活费"

        2026-03-09 * "证券买入"
          Assets:Sec 100 SEC_159915 {3.00 CNY}
            fund: "生活费"
          Assets:Bank -300.10 CNY
            fund: "生活费"
          Expenses:Fee 0.10 CNY
            budget: "投资费用"

        2026-03-10 * "证券卖出"
          Assets:Sec -100 SEC_159915 {3.00 CNY, 2026-03-09} @ 4.00 CNY
            fund: "生活费"
          Assets:Bank 399.90 CNY
            fund: "生活费"
          Expenses:Fee 0.10 CNY
            budget: "投资费用"
          Income:Invest -100.00 CNY
            budget: "投资"
        """,
    )

    analysis = compute(config, "2026-03")
    assert analysis.status == "certified", [
        (issue.code, issue.problem, issue.evidence) for issue in analysis.issues
    ]

    entries, errors, _ = loader.load_file(str(tmp_path / "main.bean"))
    assert not errors

    expected = {
        "income": Decimal("0"),
        "expense": Decimal("0"),
        "borrowed": Decimal("0"),
        "repaid": Decimal("0"),
    }
    for entry in entries:
        if not isinstance(entry, data.Transaction) or entry.date < analysis.period_start:
            continue
        for posting in entry.postings:
            if posting.units.currency != "CNY":
                continue
            if posting.meta.get("budget") == "-":
                continue
            if posting.account.startswith("Income:"):
                expected["income"] += -posting.units.number
            elif posting.account.startswith("Expenses:"):
                expected["expense"] += posting.units.number
            elif posting.account.startswith("Liabilities:"):
                if posting.units.number < 0:
                    expected["borrowed"] += -posting.units.number
                else:
                    expected["repaid"] += posting.units.number

    def event_total(kind: str) -> Decimal:
        return sum(
            (
                event.amount
                for event in analysis.events
                if event.kind == kind and event.currency == "CNY"
            ),
            Decimal("0"),
        )

    assert event_total("income") == expected["income"]
    assert event_total("expense") == expected["expense"]
    assert event_total("debt_borrowed") == expected["borrowed"]
    assert event_total("debt_repaid") == expected["repaid"]
    # 260 差旅代收代付 + 100 刷卡，都是负债增加。
    assert expected["borrowed"] == Decimal("360")
