"""导出格式测试：文本、JSON、CSV、待审清单、原子写和确定性。"""

import csv
import io
import json
import textwrap
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from budget_tool import export
from budget_tool.engine import compute
from budget_tool.export import (
    ISSUES_CSV_HEADER,
    REPORT_CSV_HEADER,
    ExportError,
    export_text,
    issues_csv,
    issues_document,
    report_csv,
    report_document,
    text_export,
    write_export,
)
from budget_tool.model import Issue, Source
from budget_tool.report import render

CONFIG = """\
ledger:
  path: main.bean
  cutover: '2026-03-01'
  opening:
    Assets:Bank:Daily:
      CNY:
        生活费: '1000'
    Assets:Bank:Savings:
      CNY:
        储蓄: '500'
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

LEDGER = """\
option "operating_currency" "CNY"
2026-01-01 open Assets:Bank:Daily CNY
2026-01-01 open Assets:Bank:Savings CNY
2026-01-01 open Equity:Init CNY
2026-01-01 open Expenses:Food CNY
2026-01-01 open Income:Salary CNY
2026-01-01 open Liabilities:CreditCard CNY

2026-02-28 * "期初"
  Assets:Bank:Daily 1000 CNY
    fund: "生活费"
  Assets:Bank:Savings 500 CNY
    fund: "储蓄"
  Equity:Init -1500 CNY

2026-03-10 * "午饭"
  Expenses:Food 30.123456789 CNY
    budget: "生活开销"
    tracking: "午饭"
  Assets:Bank:Daily -30.123456789 CNY

2026-03-11 * "工资"
  Assets:Bank:Daily 1234.56789 CNY
    fund: "自由资金"
  Income:Salary -1234.56789 CNY

2026-03-20 * "转入储蓄"
  Assets:Bank:Daily -100 CNY
    fund: "生活费"
  Assets:Bank:Savings 100 CNY
    fund: "储蓄"

2026-03-25 * "借入"
  Assets:Bank:Daily 50 CNY
    fund: "自由资金"
  Liabilities:CreditCard -50 CNY
    budget: "信用卡"
"""

BUDGET = """\
purposes: [生活费, 储蓄]
periods:
  '2026-03-01':
    expense_targets:
      生活开销: 1000
    allocation_targets:
      储蓄: 100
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

SECURITIES_LEDGER = """\
option "operating_currency" "CNY"
2026-01-01 open Assets:Cash CNY
2026-01-01 open Assets:Sec SEC_159915
2026-01-01 open Equity:Init CNY
2026-01-01 open Expenses:Fee CNY
2026-01-01 open Income:Gain CNY

2026-02-28 * "期初"
  Assets:Cash 1000 CNY
  Equity:Init -1000 CNY

2026-03-10 * "买入"
  Assets:Sec 100 SEC_159915 {3.00 CNY}
    fund: "投资"
  Assets:Cash -300.10 CNY
    fund: "投资"
  Expenses:Fee 0.10 CNY
    budget: "投资费用"

2026-03-20 * "卖出"
  Assets:Sec -40 SEC_159915 {3.00 CNY} @ 3.10 CNY
    fund: "投资"
  Assets:Cash 123.90 CNY
    fund: "投资"
  Expenses:Fee 0.10 CNY
    budget: "投资费用"
  Income:Gain -4.00 CNY
"""

REPORT_KEYS = [
    "tool",
    "schema",
    "mode",
    "period",
    "currency",
    "status",
    "totals",
    "cycle",
    "overview",
    "limits",
    "allocations",
    "range_movements",
    "balances",
    "tracking",
    "debts",
    "unbudgeted",
    "events",
    "transfer_mismatches",
    "securities",
    "securities_lots",
    "securities_realized",
    "flow_books",
    "defaults",
    "warnings",
    "issues",
]


def _write_case(tmp_path: Path, *, transaction_tag: bool = False) -> Path:
    """写一份最小账本，返回 config 路径；transaction_tag 时造待审数据。"""

    ledger = LEDGER
    if transaction_tag:
        ledger = ledger.replace(
            '2026-03-10 * "午饭"\n',
            '2026-03-10 * "午饭"\n  fund: "生活费"\n',
        )
    (tmp_path / "main.bean").write_text(ledger, encoding="utf-8")
    (tmp_path / "config.yml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(BUDGET, encoding="utf-8")
    return tmp_path / "config.yml"


def _certified(tmp_path: Path):
    return compute(_write_case(tmp_path), "2026-03")


def _pending(tmp_path: Path):
    return compute(_write_case(tmp_path, transaction_tag=True), "2026-03")


def _assert_no_float(value, where: str = "document") -> None:
    """金额不能以 float/Decimal 对象出现在文档里。"""

    assert not isinstance(value, float), f"{where} 出现了浮点数：{value!r}"
    assert not isinstance(value, Decimal), f"{where} 出现了 Decimal 对象"
    if isinstance(value, dict):
        for key, item in value.items():
            _assert_no_float(item, f"{where}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _assert_no_float(item, f"{where}[{index}]")


def _issue(
    code: str,
    *,
    file: str = "main.bean",
    line: int = 1,
) -> Issue:
    return Issue(
        code=code,
        at=Source(file, line),
        problem=f"{code} 问题",
        evidence=f"{file}:{line} 证据",
        fix="改成分录级标签",
        after="修好后重新运行",
        details=("细节一", "细节二"),
    )


# ---------------------------------------------------------------- 报告 JSON


def test_report_document_has_stable_keys_and_decimal_strings(tmp_path: Path) -> None:
    analysis = _certified(tmp_path)

    document = report_document(analysis)

    assert list(document) == REPORT_KEYS
    assert document["tool"] == "beancount-budget"
    assert document["schema"] == 1
    assert document["mode"] == "month"
    assert document["status"] == "certified"
    assert document["currency"] == "CNY"
    assert document["period"] == {
        "start": "2026-03-01",
        "end": "2026-03-31",
        "as_of": analysis.as_of.isoformat(),
    }
    assert document["cycle"]["cap_start"] == "2026-03-01"
    # 只有一个日期键时限额周期还没结束，cap_end 为 null。
    assert document["cycle"]["cap_end"] is None

    # 金额全部是精确十进制字符串，完整精度不四舍五入，也没有浮点。
    assert document["overview"]["income"] == "1234.56789"
    assert document["overview"]["expense"] == "30.123456789"
    assert isinstance(document["overview"]["income"], str)
    assert document["overview"]["income_default"] == "1234.56789"
    _assert_no_float(document)
    json.dumps(document, ensure_ascii=False)

    assert document["limits"][0] == {
        "name": "生活开销",
        "kind": "limit",
        "plan": "1000",
        "carryover": "1000",
        "spent": "30.123456789",
        "theoretical_remaining": "969.876543211",
        "actual_remaining": "869.876543211",
        "max_spendable": "869.876543211",
        "overspend": "0",
        "cash_shortfall": "0",
        "status": "正常",
        "currency": "CNY",
    }
    allocation = document["allocations"][0]
    assert allocation["name"] == "储蓄"
    assert allocation["kind"] == "growth"
    assert allocation["month"] == "2026-03"
    assert allocation["plan"] == "100"
    assert allocation["net_allocation"] == "100"
    assert allocation["difference"] == "0"
    assert allocation["balance"] == "600"

    balances = {
        (row["account"], row["subject"]): row["balance"]
        for row in document["balances"]
    }
    assert balances[("Assets:Bank:Daily", "生活费")] == "869.876543211"
    assert document["debts"] == [
        {"subject": "信用卡", "balance": "50", "currency": "CNY"}
    ]
    assert document["tracking"] == [
        {
            "name": "午饭",
            "expense": "30.123456789",
            "refund": "0",
            "net": "30.123456789",
            "currency": "CNY",
        }
    ]
    assert document["defaults"] == {
        "income_purpose": "自由资金",
        "expense_purpose": "生活费",
        "expense_category": "生活开销",
        "income_category": "自由资金",
    }
    assert document["issues"] == []
    assert all(
        event["date"].startswith("2026-03") for event in document["events"]
    )
    source = document["events"][0]["source"]
    assert source is not None and "main.bean:" in source


def test_pending_report_document_keeps_empty_lists(tmp_path: Path) -> None:
    analysis = _pending(tmp_path)

    document = report_document(analysis)

    assert analysis.status == "pending"
    assert document["status"] == "pending"
    assert document["balances"] == []
    assert document["limits"] == []
    assert document["allocations"] == []
    assert document["events"] == []
    # 待审时不编造数字：空列表照实导出。
    assert len(document["issues"]) == len(analysis.issues) > 0
    assert document["issues"][0]["fix"]
    assert document["cycle"]["cap_start"] is None


# ---------------------------------------------------------------- 报告 CSV


def test_report_csv_header_and_values(tmp_path: Path) -> None:
    analysis = _certified(tmp_path)

    text = report_csv(analysis)

    assert text.splitlines()[0] == REPORT_CSV_HEADER
    assert text.endswith("\n")
    assert "\\u" not in text  # 中文原样，不转义
    assert "生活开销" in text
    rows = list(csv.reader(io.StringIO(text)))
    width = len(REPORT_CSV_HEADER.split(","))
    assert all(len(row) == width for row in rows)

    by_section: dict[str, list[list[str]]] = {}
    for row in rows[1:]:
        by_section.setdefault(row[0], []).append(row)

    for section in (
        "overview",
        "limits",
        "allocations",
        "balances",
        "tracking",
        "debts",
        "events",
    ):
        assert section in by_section
    assert "securities" not in by_section  # 空分区不出行，但 JSON 键仍在

    amounts = {row[2]: row[17] for row in by_section["overview"]}
    assert amounts["income"] == "1234.56789"
    assert amounts["expense"] == "30.123456789"
    # 金额列不带千分位。
    for row in rows[1:]:
        assert "," not in row[17]

    limit = by_section["limits"][0]
    assert limit[2] == "生活开销"
    assert limit[5] == "1000"
    assert limit[6] == "30.123456789"
    assert limit[7] == "869.876543211"
    assert "status=正常" in limit[18]

    track = by_section["tracking"][0]
    assert track[2] == "午饭"
    assert track[17] == "30.123456789"
    assert "expense=30.123456789" in track[18]
    assert "refund=0" in track[18]

    debt = by_section["debts"][0]
    assert debt[2] == "信用卡"
    assert debt[8] == "50"
    assert debt[4] == "CNY"


def test_securities_and_realized_are_exported(tmp_path: Path) -> None:
    (tmp_path / "main.bean").write_text(SECURITIES_LEDGER, encoding="utf-8")
    (tmp_path / "config.yml").write_text(SECURITIES_CONFIG, encoding="utf-8")
    (tmp_path / "budget.yml").write_text(
        "periods:\n  '2026-03': {}\n", encoding="utf-8"
    )
    analysis = compute(tmp_path / "config.yml", "2026-03")
    assert analysis.status == "certified"

    document = report_document(analysis)

    assert document["securities"] == [
        {
            "account": "Assets:Sec",
            "symbol": "SEC_159915",
            "fund": "投资",
            "currency": "CNY",
            "quantity": "60",
            "cost": "180.00",
            "cost_unit": "3.00",
        }
    ]
    assert document["securities_realized"] == [
        {
            "account": "Assets:Sec",
            "symbol": "SEC_159915",
            "fund": "投资",
            "currency": "CNY",
            "amount": "4.00",
        }
    ]

    text = report_csv(analysis)
    assert "securities,holding,SEC_159915,Assets:Sec,CNY," in text
    assert "securities_realized,realized,SEC_159915,Assets:Sec,CNY," in text
    assert "fund=投资" in text
    assert "\\u" not in text


# ---------------------------------------------------------------- 待审清单


def test_issues_document_and_csv_have_actionable_fields(tmp_path: Path) -> None:
    analysis = _pending(tmp_path)

    document = issues_document(analysis)

    assert document["status"] == "pending"
    assert document["tool"] == "beancount-budget"
    assert document["schema"] == 1
    assert document["total"] == len(document["issues"]) == len(analysis.issues)
    assert sum(group["count"] for group in document["groups"]) == document["total"]
    assert document["groups"] == [
        {"key": "structure", "label": "结构：交易级标签", "count": 1}
    ]

    entry = document["issues"][0]
    assert entry["index"] == 1
    assert entry["code"] == "TXN_TAG"
    assert entry["group"] == "structure"
    assert entry["line"] > 0
    assert Path(entry["file"]).name == "main.bean"
    assert "main.bean" in entry["evidence"]
    assert "fund" in entry["problem"]
    assert entry["fix"]
    assert entry["after"]
    assert isinstance(entry["details"], list)

    text = issues_csv(analysis)
    assert text.splitlines()[0] == ISSUES_CSV_HEADER
    assert text.endswith("\n")
    assert "\\u" not in text
    assert "交易级" in text
    rows = list(csv.reader(io.StringIO(text)))
    assert len(rows) == document["total"] + 1
    assert all(len(row) == len(ISSUES_CSV_HEADER.split(",")) for row in rows)
    row = rows[1]
    assert row[0] == "1"
    assert row[1] == "TXN_TAG"
    assert row[2] == "structure"
    assert Path(row[3]).name == "main.bean"
    assert row[4] == str(entry["line"])
    assert all(row[index] for index in (5, 6, 7, 8))


def test_issue_grouping_is_stable_and_sorted(tmp_path: Path) -> None:
    analysis = _certified(tmp_path)
    issues = (
        _issue("LEDGER_ERROR", line=9),
        _issue("DEBT_OVERPAID", line=8),
        _issue("CONVERSION_COST_MISSING", line=7),
        _issue("SECURITIES_COST_MISSING", line=6),
        _issue("TXN_TAG", line=5),
        _issue("SECURITIES_AMOUNT_MISMATCH", line=4),
        _issue("OPENING_MISSING", line=3),
    )
    pending = replace(analysis, status="pending", issues=issues)

    document = issues_document(pending)

    assert document["total"] == 7
    assert [group["key"] for group in document["groups"]] == [
        "purpose",
        "slice",
        "structure",
        "securities",
        "conversion",
        "debt",
        "other",
    ]
    assert [group["count"] for group in document["groups"]] == [1] * 7
    assert [entry["index"] for entry in document["issues"]] == list(range(1, 8))
    # 按 (file, line) 排序，与输入顺序无关。
    assert [entry["line"] for entry in document["issues"]] == [3, 4, 5, 6, 7, 8, 9]
    assert issues_document(pending) == document


# ---------------------------------------------------------------- 原子写


def test_write_export_utf8_newline_and_no_overwrite(tmp_path: Path) -> None:
    target = tmp_path / "导出.json"
    write_export("中文内容", target)

    assert target.read_bytes() == "中文内容\n".encode("utf-8")

    with pytest.raises(ExportError, match="目标文件已存在"):
        write_export("新内容", target)
    assert target.read_bytes() == "中文内容\n".encode("utf-8")

    keep = tmp_path / "keep.txt"
    write_export("已有换行\n", keep)
    assert keep.read_bytes() == "已有换行\n".encode("utf-8")

    missing = tmp_path / "不存在" / "out.txt"
    with pytest.raises(ExportError, match="目标目录不存在"):
        write_export("x", missing)
    assert not missing.exists()
    assert list(tmp_path.glob("*.tmp")) == []


def test_write_export_cleans_temp_file_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "out.txt"

    def boom(source, destination):  # noqa: ANN001 - 测试替身
        raise OSError("磁盘写满")

    monkeypatch.setattr(export.os, "replace", boom)

    with pytest.raises(ExportError, match="写入导出文件失败"):
        write_export("内容", target)

    assert not target.exists()
    assert list(tmp_path.glob(".out.txt.*.tmp")) == []
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------- 确定性/入口


def test_two_exports_are_byte_identical(tmp_path: Path) -> None:
    analysis = _certified(tmp_path)

    assert report_csv(analysis) == report_csv(analysis)
    assert report_document(analysis) == report_document(analysis)
    assert export_text(analysis, "report", "json") == export_text(
        analysis, "report", "json"
    )
    assert text_export(analysis) == text_export(analysis)

    pending_dir = tmp_path / "pending"
    pending_dir.mkdir()
    pending = _pending(pending_dir)
    assert issues_csv(pending) == issues_csv(pending)
    assert issues_document(pending) == issues_document(pending)


def test_export_text_dispatch_and_illegal_combinations(tmp_path: Path) -> None:
    analysis = _certified(tmp_path)

    assert export_text(analysis, "report", "text") == text_export(analysis)
    assert export_text(analysis, "report", "text") == render(analysis)
    assert export_text(analysis, "report", "json") == (
        json.dumps(report_document(analysis), ensure_ascii=False, indent=2) + "\n"
    )
    assert export_text(analysis, "report", "csv") == report_csv(analysis)

    pending_dir = tmp_path / "pending"
    pending_dir.mkdir()
    pending = _pending(pending_dir)
    assert export_text(pending, "issues", "json") == (
        json.dumps(issues_document(pending), ensure_ascii=False, indent=2) + "\n"
    )
    assert export_text(pending, "issues", "csv") == issues_csv(pending)
    assert "待审清单" in export_text(pending, "issues", "text")
    assert "已认证" in export_text(analysis, "issues", "text")

    with pytest.raises(ExportError, match="导出类型"):
        export_text(analysis, "bogus", "text")
    with pytest.raises(ExportError, match="导出格式"):
        export_text(analysis, "report", "xml")
    with pytest.raises(ExportError, match="导出格式"):
        export_text(analysis, "issues", "yaml")


def test_export_text_writes_file_when_path_given(tmp_path: Path) -> None:
    analysis = _certified(tmp_path)
    target = tmp_path / "report.json"

    text = export_text(analysis, "report", "json", path=target)
    assert target.read_text(encoding="utf-8") == text
    assert json.loads(text)["status"] == "certified"

    with pytest.raises(ExportError, match="目标文件已存在"):
        export_text(analysis, "report", "json", path=target)

    pending_dir = tmp_path / "pending"
    pending_dir.mkdir()
    pending = _pending(pending_dir)
    pending_path = tmp_path / "issues.csv"
    csv_text = export_text(pending, "issues", "csv", path=pending_path)
    assert pending_path.read_text(encoding="utf-8") == csv_text
    assert pending.status == "pending"

def test_report_document_totals_match_the_text_report(tmp_path: Path) -> None:
    """总览数字只有一份来源：JSON 的 totals 与文本报告逐字一致。"""

    analysis = _certified(tmp_path)
    document = report_document(analysis)
    totals = document["totals"]

    assert totals["currency"] == "CNY"
    # 期初 1500 + 工资 1234.56789 + 借入 50 - 午饭 30.123456789；划转不改变合计。
    assert totals["purpose_balance"] == "2754.444433211"
    assert totals["unbudgeted_balance"] == "0"
    assert totals["debt_balance"] == "50"
    assert totals["securities_cost"] == "0"
    assert totals["flow_book"] == "0"
    assert totals["purposes"] == [
        {"subject": "储蓄", "currency": "CNY", "balance": "600"},
        {"subject": "生活费", "currency": "CNY", "balance": "869.876543211"},
        {"subject": "自由资金", "currency": "CNY", "balance": "1284.56789"},
    ]

    text = render(analysis)
    assert "用途余额合计（CNY）：2754.444433211" in text
    assert totals["warning_count"] == int(text.split("警告：")[1].split(" 项")[0])
