"""`audit.py` 的纯逻辑测试：四段文本、根因分组、排序、筛选与安全边界。"""

from datetime import date
from types import SimpleNamespace

import pytest

from budget_tool.audit import (
    IssueGroup,
    certified_text,
    group_choices,
    group_issues,
    issue_detail_text,
    issue_group,
    issue_text,
    ordered_issues,
    pending_text,
)
from budget_tool.model import Issue, Source


def _issue(
    code: str,
    *,
    file: str | None = "main.bean",
    line: int = 0,
    problem: str = "示例问题",
    evidence: str = "main.bean:1 金额 100.00",
    fix: str = "补写 fund 标签",
    after: str = "重算后消失",
    details: tuple[str, ...] = (),
) -> Issue:
    """构造一条待审；`file=None` 表示位置未知。"""

    return Issue(
        code=code,
        at=None if file is None else Source(file, line),
        problem=problem,
        evidence=evidence,
        fix=fix,
        after=after,
        details=details,
    )


def _analysis(
    *issues: Issue,
    period_start: date = date(2026, 10, 1),
    period_end: date = date(2026, 10, 31),
    as_of: date = date(2026, 10, 20),
    mode: str = "month",
) -> SimpleNamespace:
    """最简 `Analysis` 替身：audit 只读这几个字段。"""

    return SimpleNamespace(
        period_start=period_start,
        period_end=period_end,
        as_of=as_of,
        mode=mode,
        issues=tuple(issues),
    )


# 1. 四段标题与 details 的顺序；空字段兜底。
def test_issue_text_has_four_sections_in_order() -> None:
    issue = _issue(
        "VOLUNTARY_NEGATIVE",
        file="main.bean",
        line=42,
        details=("交易前账户余额：1000.00",),
    )

    lines = issue_text(issue)

    labels = ("文件：", "问题：", "证据：", "怎么改：", "改完预期：")
    indexes = [
        next(index for index, line in enumerate(lines) if line.startswith(label))
        for label in labels
    ]
    assert indexes == sorted(indexes)
    assert "main.bean:42" in lines[indexes[0]]
    assert lines[-1] == "交易前账户余额：1000.00"


def test_issue_text_handles_empty_fields() -> None:
    issue = Issue(
        code="FUTURE_UNKNOWN_CODE",
        at=None,
        problem="",
        evidence="",
        fix="",
        after="",
        details=(),
    )

    lines = issue_text(issue)

    assert lines[0] == "文件：未知位置"
    assert lines[1] == "问题：（无）"
    assert lines[2] == "证据：（无）"
    assert lines[3] == "怎么改：（无）"
    assert lines[4] == "改完预期：（无）"
    # 相关文本函数不因为空字段崩溃。
    assert "未知位置" in pending_text(_analysis(issue))
    assert issue_detail_text(issue, 1, 1).startswith("待审 1/1")


# 2. 错误码到根因组的映射，以及未知码兜底。
@pytest.mark.parametrize(
    ("code", "expected_key", "expected_label"),
    [
        ("FUND_SOURCE_AMBIGUOUS", "purpose", "缺用途标签/期初缺失"),
        ("TRANSFER_INHERIT_AMBIGUOUS", "purpose", "缺用途标签/期初缺失"),
        ("FLOW_BALANCE_PURPOSE_MISSING", "purpose", "缺用途标签/期初缺失"),
        ("ACCOUNT_DECLARATION_MISSING", "purpose", "缺用途标签/期初缺失"),
        ("OPENING_MISSING", "purpose", "缺用途标签/期初缺失"),
        ("OPENING_MISMATCH", "purpose", "缺用途标签/期初缺失"),
        ("OPENING_EXTRA", "purpose", "缺用途标签/期初缺失"),
        # 证券金额不匹配按“切片与金额”归组，优先于 SECURITIES_ 前缀。
        ("SECURITIES_AMOUNT_MISMATCH", "slice", "切片与金额"),
        ("SLICE_FUTURE", "slice", "切片与金额"),
        ("VOLUNTARY_NEGATIVE", "slice", "切片与金额"),
        ("TXN_TAG", "structure", "结构：交易级标签"),
        ("SECURITIES_PRICE_MISSING", "securities", "证券成本/价格/批次"),
        ("SECURITIES_FUND_MISSING", "securities", "证券成本/价格/批次"),
        ("CONVERSION_INTEREST_MISMATCH", "conversion", "本金保全转换"),
        ("DEBT_OVERPAID", "debt", "负债"),
        ("FUTURE_UNKNOWN_CODE", "other", "其他"),
        ("", "other", "其他"),
    ],
)
def test_issue_group_mapping(
    code: str, expected_key: str, expected_label: str
) -> None:
    assert issue_group(code) == (expected_key, expected_label)
    # 传 `Issue` 实例和传错误码字符串结果一致。
    assert issue_group(_issue(code)) == (expected_key, expected_label)


def test_issue_group_same_code_stays_in_same_group() -> None:
    first = _issue("FUND_SOURCE_AMBIGUOUS", file="a.bean", line=1)
    second = _issue("FUND_SOURCE_AMBIGUOUS", file="b.bean", line=2)

    assert issue_group(first) == issue_group(second)


# 3. 分组计数与顺序；IssueGroup.count。
def test_group_issues_count_and_order() -> None:
    issues = (
        _issue("FUND_SOURCE_AMBIGUOUS", file="main.bean", line=1),
        _issue("FUND_SOURCE_AMBIGUOUS", file="main.bean", line=2),
        _issue("VOLUNTARY_NEGATIVE", file="main.bean", line=3),
        _issue("VOLUNTARY_NEGATIVE", file="main.bean", line=4),
        _issue("VOLUNTARY_NEGATIVE", file="main.bean", line=5),
        _issue("TXN_TAG", file="main.bean", line=6),
        _issue("DEBT_OVERPAID", file="main.bean", line=7),
        _issue("FUTURE_UNKNOWN_CODE", file="main.bean", line=8),
    )
    analysis = _analysis(*issues)

    groups = group_issues(analysis)

    assert [group.count for group in groups] == [3, 2, 1, 1, 1]
    assert [group.count for group in groups] == [
        len(group.issues) for group in groups
    ]
    # 条数相同时按组标签升序。
    tie_labels = [group.label for group in groups[2:]]
    assert tie_labels == sorted(tie_labels)
    # 同一 code 全部落在同一个组里。
    fund_group = next(group for group in groups if "FUND_SOURCE_AMBIGUOUS" in [i.code for i in group.issues])
    assert fund_group.count == 2
    # 直接构造 IssueGroup 也能取 count。
    assert IssueGroup(key="k", label="标签", issues=issues[:2]).count == 2


# 4. pending_text 顶部修复计划、总数、统计截止日与 group 过滤。
def test_pending_text_plan_and_group_filter() -> None:
    issues = (
        _issue("FUND_SOURCE_AMBIGUOUS", file="main.bean", line=42),
        _issue("VOLUNTARY_NEGATIVE", file="main.bean", line=42),
        _issue("VOLUNTARY_NEGATIVE", file="main.bean", line=57),
        _issue("OPENING_MISSING", file="config.yml", line=0),
        _issue("TXN_TAG", file=None),
    )
    analysis = _analysis(*issues)

    text = pending_text(analysis)

    assert "2026-10-01 待审清单（共 5 条，统计截止 2026-10-20）" in text
    assert "【修复计划】" in text
    assert "共 5 条 / 4 笔交易" in text
    assert "缺用途标签/期初缺失" in text
    assert "切片与金额" in text
    # 同一笔交易多条要显式标出。
    assert "同一笔交易的多条：" in text
    assert "main.bean:42（2 条" in text
    # 条目仍保留原来的文件:行号、四段建议和 details。
    assert "main.bean:42" in text
    assert "证据：" in text
    assert "怎么改：" in text
    assert "改完预期：" in text

    filtered = pending_text(analysis, group="slice")

    assert "筛选：切片与金额（当前 2 条 / 共 5 条）" in filtered
    assert "【修复计划】当前 2 条 / 共 5 条" in filtered
    assert "VOLUNTARY_NEGATIVE" in filtered
    assert "FUND_SOURCE_AMBIGUOUS" not in filtered
    assert "OPENING_MISSING" not in filtered
    assert "TXN_TAG" not in filtered

    # 未知筛选 key 不崩溃，展示 0 条。
    unknown = pending_text(analysis, group="not-a-group")
    assert "当前 0 条 / 共 5 条" in unknown

    assert "共 0 条" not in pending_text(analysis)


def test_pending_text_empty_and_salary_header() -> None:
    empty = pending_text(_analysis())
    assert "共 0 条，统计截止 2026-10-20" in empty
    assert "（没有待审项）" in empty

    salary = _analysis(
        _issue("TXN_TAG"),
        period_start=date(2026, 10, 10),
        period_end=date(2026, 11, 6),
        mode="salary",
    )
    assert "2026-10-10 ~ 2026-11-06 待审清单（共 1 条，统计截止 2026-10-20）" in pending_text(
        salary
    )


def test_plan_merges_same_reason_but_keeps_every_location() -> None:
    analysis = _analysis(
        _issue("FUND_SOURCE_AMBIGUOUS", file="main.bean", line=42),
        _issue("FUND_SOURCE_AMBIGUOUS", file="main.bean", line=57),
        _issue("VOLUNTARY_NEGATIVE", file="main.bean", line=57),
    )

    text = pending_text(analysis)

    # 同一原因合并成一行，但每条的位置都保留。
    assert "FUND_SOURCE_AMBIGUOUS × 2：main.bean:42、main.bean:57" in text
    # 不同原因不合并。
    assert "VOLUNTARY_NEGATIVE × 1：main.bean:57" in text


# 5. ordered_issues：同交易相邻、按文件行号排序、None 在最后。
def test_ordered_issues_same_transaction_adjacent_and_none_last() -> None:
    issues = (
        _issue("TXN_TAG", file="main.bean", line=20),
        _issue("VOLUNTARY_NEGATIVE", file="main.bean", line=10),
        _issue("FUND_SOURCE_AMBIGUOUS", file="main.bean", line=10),
        _issue("DEBT_OVERPAID", file="other.bean", line=5),
        _issue("OPENING_MISSING", file="config.yml", line=0),
        _issue("FUTURE_UNKNOWN_CODE", file=None),
    )
    analysis = _analysis(*issues)

    ordered = ordered_issues(analysis)

    locations = [
        "未知位置" if issue.at is None else str(issue.at) for issue in ordered
    ]
    assert locations == [
        "config.yml",
        "main.bean:10",
        "main.bean:10",
        "main.bean:20",
        "other.bean:5",
        "未知位置",
    ]
    # 同一笔交易的两条相邻，且根因优先级高的在前。
    assert ordered[1].code == "FUND_SOURCE_AMBIGUOUS"
    assert ordered[2].code == "VOLUNTARY_NEGATIVE"
    # 位置未知的永远在最后。
    assert ordered[-1].at is None
    # 空文件名、行号 0 不崩溃。
    odd = ordered_issues(_analysis(_issue("TXN_TAG", file="", line=0)))
    assert len(odd) == 1


# 6. issue_detail_text：标题、序号/总数、四段与 details。
def test_issue_detail_text_has_title_index_and_sections() -> None:
    issue = _issue(
        "VOLUNTARY_NEGATIVE",
        file="main.bean",
        line=42,
        details=("交易前账户余额：1000.00",),
    )

    text = issue_detail_text(issue, 2, 5)

    assert text.startswith("待审 2/5 · [VOLUNTARY_NEGATIVE] · 切片与金额")
    for label in ("文件：", "问题：", "证据：", "怎么改：", "改完预期："):
        assert label in text
    assert "main.bean:42" in text
    assert "交易前账户余额：1000.00" in text


def test_group_choices_match_groups() -> None:
    analysis = _analysis(
        _issue("FUND_SOURCE_AMBIGUOUS"),
        _issue("VOLUNTARY_NEGATIVE"),
        _issue("FUTURE_UNKNOWN_CODE"),
    )

    choices = group_choices(analysis)

    assert ("slice", "切片与金额") in choices
    assert ("purpose", "缺用途标签/期初缺失") in choices
    assert [key for key, _label in choices] == [
        group.key for group in group_issues(analysis)
    ]


# 7. 安全边界：建议文本不出现绕过规则的 fund/budget 写法。
def test_pending_text_has_no_rule_bypass_suggestions() -> None:
    analysis = _analysis(
        _issue(
            "FUND_SOURCE_AMBIGUOUS",
            fix="在资产腿下补 fund，明确这笔资金归哪个用途",
        ),
        _issue(
            "ACCOUNT_DECLARATION_MISSING",
            fix="在 ledger.accounts 下补 kind、默认 fund 或 payable",
        ),
    )

    text = pending_text(analysis)

    assert 'fund: "-"' not in text
    assert 'budget: "-"' not in text
    assert "TXN_TAG" not in text


# 8. 已认证文本保持旧语义。
def test_certified_text_keeps_semantics() -> None:
    assert certified_text(_analysis()).startswith("2026-10-01 已认证")
