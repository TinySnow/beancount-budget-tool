"""待审清单的分组、排序与文本化，供 CLI 和 TUI 共用。

这个模块只负责“排版”，保持纯粹：
- 不读文件、不访问缓存、不打印，输入 `Analysis`，输出字符串或不可变数据；
- 只使用 `Issue` 里已有的四段内容，不补写金额、不编造修复建议；
- 同一错误码的多条可以合并成一行显示，但逐条保留文件:行号；
- 不同错误码不合并，避免把不同根因混成一条；
- 每次调用都重新生成文本，不缓存结果。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .model import Analysis, Issue

# 公开 API：除 `IssueGroup` 外都是纯函数，TUI 和 CLI 直接复用。
__all__ = [
    "IssueGroup",
    "certified_text",
    "group_choices",
    "group_issues",
    "issue_detail_text",
    "issue_group",
    "issue_text",
    "ordered_issues",
    "pending_text",
]

# 根因组的固定顺序：越靠前越优先展示。这个顺序同时用作
# `ordered_issues` 在同一笔交易内的根因优先级。
_GROUP_DEFS: tuple[tuple[str, str], ...] = (
    ("purpose", "缺用途标签/期初缺失"),
    ("slice", "切片与金额"),
    ("structure", "结构：交易级标签"),
    ("securities", "证券成本/价格/批次"),
    ("conversion", "本金保全转换"),
    ("debt", "负债"),
    ("other", "其他"),
)

# 缺用途类错误码：补标签或补声明后可以一次改好。
_PURPOSE_CODES = frozenset(
    {
        "FUND_SOURCE_AMBIGUOUS",
        "TRANSFER_INHERIT_AMBIGUOUS",
        "FLOW_BALANCE_PURPOSE_MISSING",
        # 与上一条同根因：流水账户缺少用途。
        "FLOW_PURPOSE_MISSING",
        "ACCOUNT_DECLARATION_MISSING",
        "OPENING_MISSING",
        "OPENING_MISMATCH",
        "OPENING_EXTRA",
    }
)

# 切片不守恒类错误码。`SECURITIES_AMOUNT_MISMATCH` 虽然属于证券前缀，
# 但根因是切片金额不守恒，必须先于 `SECURITIES_*` 前缀规则匹配。
_SLICE_CODES = frozenset(
    {
        "SECURITIES_AMOUNT_MISMATCH",
        "VOLUNTARY_NEGATIVE",
    }
)


@dataclass(frozen=True)
class IssueGroup:
    """一个根因组：同一类根因的待审集合。"""

    key: str
    label: str
    issues: tuple[Issue, ...]

    @property
    def count(self) -> int:
        """这个根因组里的待审条数。"""

        return len(self.issues)


def _code_of(issue_or_code: Issue | str) -> str:
    """取出错误码：既接受 `Issue`，也接受裸字符串，未知输入不会崩溃。"""

    code = getattr(issue_or_code, "code", issue_or_code)
    return str(code).strip().upper()


def issue_group(issue_or_code: Issue | str) -> tuple[str, str]:
    """把一条待审或一个错误码映射到 `(根因组 key, 组标签)`。

    显式列出的错误码优先；其余按前缀归入证券、本金保全、负债、切片等
    大类；完全不认识的错误码兜底到「其他」，不抛异常。
    """

    code = _code_of(issue_or_code)
    if code in _PURPOSE_CODES:
        return _GROUP_DEFS[0]
    if code in _SLICE_CODES or code.startswith("SLICE_"):
        return _GROUP_DEFS[1]
    if code == "TXN_TAG":
        return _GROUP_DEFS[2]
    if code.startswith("SECURITIES_"):
        return _GROUP_DEFS[3]
    if code.startswith("CONVERSION_"):
        return _GROUP_DEFS[4]
    if code.startswith("DEBT_"):
        return _GROUP_DEFS[5]
    return _GROUP_DEFS[6]


def _group_priority(key: str) -> int:
    """根因组在固定顺序里的下标；未知 key 当作最后一位。"""

    for index, (group_key, _label) in enumerate(_GROUP_DEFS):
        if group_key == key:
            return index
    return len(_GROUP_DEFS) - 1


def _group_label(key: str) -> str:
    """按 key 查组标签；未知 key 返回空串，由调用方决定怎么展示。"""

    for group_key, label in _GROUP_DEFS:
        if group_key == key:
            return label
    return ""


def _group_sequence(issues: Iterable[Issue]) -> tuple[IssueGroup, ...]:
    """把一组 `Issue` 按根因分组：组按条数降序、再按标签排序。"""

    buckets: dict[str, list[Issue]] = {}
    labels: dict[str, str] = {}
    for issue in issues:
        key, label = issue_group(issue)
        buckets.setdefault(key, []).append(issue)
        labels[key] = label
    groups = [
        IssueGroup(key=key, label=labels[key], issues=tuple(items))
        for key, items in buckets.items()
    ]
    groups.sort(key=lambda group: (-group.count, group.label))
    return tuple(groups)


def group_issues(analysis: Analysis) -> tuple[IssueGroup, ...]:
    """把一次计算里的待审按根因分组；组按条数降序、再按标签排序。"""

    return _group_sequence(tuple(getattr(analysis, "issues", ()) or ()))


def _transaction_key(issue: Issue) -> tuple[str, int] | None:
    """同一笔交易的位置键：同一 Source 视为同一笔；`at is None` 单独一组。"""

    at = getattr(issue, "at", None)
    if at is None:
        return None
    file_text = str(getattr(at, "file", "") or "")
    line = int(getattr(at, "line", 0) or 0)
    return (file_text, max(line, 0))


def _ordered_sequence(issues: Iterable[Issue]) -> tuple[Issue, ...]:
    """按（来源文件、行号、根因优先级）排序，`at is None` 放最后。

    同一笔交易的多条待审共用同一个 Source，所以会自然相邻。
    """

    def sort_key(issue: Issue) -> tuple[int, str, int, int, str]:
        key, _label = issue_group(issue)
        priority = _group_priority(key)
        transaction = _transaction_key(issue)
        if transaction is None:
            return (1, "", 0, priority, issue.code)
        file_text, line = transaction
        return (0, file_text, line, priority, issue.code)

    return tuple(sorted(issues, key=sort_key))


def ordered_issues(analysis: Analysis) -> tuple[Issue, ...]:
    """按（来源文件、行号、根因优先级）排序后的待审条目。"""

    return _ordered_sequence(tuple(getattr(analysis, "issues", ()) or ()))


def group_choices(analysis: Analysis) -> tuple[tuple[str, str], ...]:
    """当前待审里出现的根因组 `(key, label)`，可直接给 TUI 的筛选列表。"""

    return tuple((group.key, group.label) for group in group_issues(analysis))


def _location_text(issue: Issue) -> str:
    """位置文本：优先保持 `文件:行号` 原样；缺失时用可读的兜底。"""

    at = getattr(issue, "at", None)
    if at is None:
        return "未知位置"
    file_text = str(getattr(at, "file", "") or "")
    line = int(getattr(at, "line", 0) or 0)
    if not file_text:
        return f"未知文件:{line}" if line > 0 else "未知位置"
    return f"{file_text}:{line}" if line > 0 else file_text


def _safe_text(value: object) -> str:
    """把可能为空或不是字符串的字段转成可展示文本，空值用 `（无）` 兜底。"""

    text = "" if value is None else str(value).strip()
    return text or "（无）"


def issue_text(issue: Issue) -> list[str]:
    """一条待审的正文：依次是文件、问题、证据、怎么改、改完预期，再附 details。"""

    lines = [
        f"文件：{_location_text(issue)}",
        f"问题：{_safe_text(getattr(issue, 'problem', ''))}",
        f"证据：{_safe_text(getattr(issue, 'evidence', ''))}",
        f"怎么改：{_safe_text(getattr(issue, 'fix', ''))}",
        f"改完预期：{_safe_text(getattr(issue, 'after', ''))}",
    ]
    details = getattr(issue, "details", ()) or ()
    lines.extend(str(detail) for detail in details)
    return lines


def issue_detail_text(issue: Issue, index: int, total: int) -> str:
    """TUI 按 Enter 展示的完整建议：标题、序号、四段和 details。"""

    _key, label = issue_group(issue)
    position = f"{index}/{total}" if total > 0 else str(index)
    title = f"待审 {position} · [{issue.code}] · {label}"
    return "\n".join([title, *issue_text(issue)])


def _transaction_summary(issues: Sequence[Issue]) -> tuple[int, int]:
    """返回（条数，交易笔数）；同一文件:行号算一笔交易，未知位置算一笔。"""

    keys = {_transaction_key(issue) for issue in issues}
    return len(issues), len(keys)


def _location_list(issues: Sequence[Issue]) -> str:
    """把多条待审的位置合并成可搜索的列表，保留顺序和重复次数。"""

    order: list[str] = []
    counts: dict[str, int] = {}
    for issue in issues:
        location = _location_text(issue)
        if location not in counts:
            order.append(location)
            counts[location] = 0
        counts[location] += 1
    return "、".join(
        f"{location}×{counts[location]}" if counts[location] > 1 else location
        for location in order
    )


def _merged_code_lines(issues: Sequence[Issue]) -> list[str]:
    """同一根因组内按错误码合并展示：一条错误码一行，列出全部位置。

    不同错误码不合并，保证不同原因不会混在一起。
    """

    order: list[str] = []
    grouped: dict[str, list[Issue]] = {}
    for issue in issues:
        if issue.code not in grouped:
            order.append(issue.code)
            grouped[issue.code] = []
        grouped[issue.code].append(issue)
    return [
        f"{code} × {len(grouped[code])}：{_location_list(grouped[code])}"
        for code in order
    ]


def _multi_transaction_lines(issues: Sequence[Issue]) -> list[str]:
    """找出同一笔交易有多条待审的情况，供修复计划显式标注。"""

    buckets: dict[tuple[str, int] | None, list[Issue]] = {}
    for issue in issues:
        buckets.setdefault(_transaction_key(issue), []).append(issue)
    result: list[str] = []
    for items in buckets.values():
        if len(items) < 2:
            continue
        codes: list[str] = []
        for issue in items:
            if issue.code not in codes:
                codes.append(issue.code)
        result.append(
            f"{_location_text(items[0])}（{len(items)} 条：{'、'.join(codes)}）"
        )
    return result


def _header(analysis: Analysis) -> str:
    """待审清单首行：日期、条数、统计截止日。

    精简的 `Analysis`（旧测试或轻量调用）可能没有 `as_of`，此时退回
    只显示条数的简短标题，保持向后兼容。
    """

    issues = tuple(getattr(analysis, "issues", ()) or ())
    count = len(issues)
    period_start = getattr(analysis, "period_start", None)
    start_text = f"{period_start:%Y-%m-%d}" if period_start is not None else ""
    as_of = getattr(analysis, "as_of", None)
    if as_of is None:
        return f"{start_text} 待审清单（{count} 条）" if start_text else f"待审清单（{count} 条）"
    if getattr(analysis, "mode", "month") == "salary":
        period_end = getattr(analysis, "period_end", None)
        if period_end is not None:
            return (
                f"{start_text} ~ {period_end:%Y-%m-%d} 待审清单"
                f"（共 {count} 条，统计截止 {as_of:%Y-%m-%d}）"
            )
    return f"{start_text} 待审清单（共 {count} 条，统计截止 {as_of:%Y-%m-%d}）"


def _render_plan(
    issues: tuple[Issue, ...], total: int, *, filtered: bool
) -> list[str]:
    """渲染顶部「修复计划」：按根因分组，标注笔数和同交易多条。"""

    groups = _group_sequence(issues)
    count, transactions = _transaction_summary(issues)
    if filtered:
        lines = [f"【修复计划】当前 {count} 条 / 共 {total} 条，按根因分组："]
    else:
        lines = [
            f"【修复计划】共 {count} 条 / {transactions} 笔交易，"
            "按根因分组（优先显示一次能修好的组）："
        ]
    if not groups:
        lines.append("  （没有匹配的根因组）" if filtered else "  （没有待审项）")
        return lines
    for index, group in enumerate(groups, start=1):
        group_count, group_transactions = _transaction_summary(group.issues)
        lines.append(
            f"  {index}. {group.label} · {group_count} 条 / "
            f"{group_transactions} 笔交易"
        )
        for merged in _merged_code_lines(group.issues):
            lines.append(f"     - {merged}")
    multi = _multi_transaction_lines(issues)
    if multi:
        lines.append("  同一笔交易的多条：" + "；".join(multi))
    return lines


def _render_items(
    issues: tuple[Issue, ...], total: int, *, filtered: bool
) -> list[str]:
    """渲染逐条待审：每条都带完整的四段建议。"""

    if filtered:
        header = (
            f"【待审条目】当前 {len(issues)} 条 / 共 {total} 条，"
            "按文件、行号和根因排序："
        )
    else:
        header = f"【待审条目】共 {len(issues)} 条，按文件、行号和根因排序："
    lines = [header]
    if not issues:
        lines.append("  （无）")
        return lines
    for index, issue in enumerate(issues, start=1):
        _key, label = issue_group(issue)
        lines.append(f"{index}. [{issue.code}] {label}")
        for text_line in issue_text(issue):
            lines.append(f"   {text_line}")
        lines.append("")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def pending_text(analysis: Analysis, *, group: str | None = None) -> str:
    """完整的待审清单文本。

    `group` 为空时展示全部；不为空时只展示该根因组，并在标题下标注
    「当前 N 条 / 共 M 条」。修复计划与条目都按同一套分组和排序生成，
    因此 CLI 和 TUI 看到的建议完全一致。
    """

    issues = tuple(getattr(analysis, "issues", ()) or ())
    total = len(issues)
    if group is None:
        selected = issues
    else:
        selected = tuple(
            issue for issue in issues if issue_group(issue)[0] == group
        )
    filtered = group is not None
    lines = [_header(analysis)]
    if filtered:
        label = _group_label(group) or group
        lines.append(f"筛选：{label}（当前 {len(selected)} 条 / 共 {total} 条）")
    lines.append("")
    lines.extend(_render_plan(selected, total, filtered=filtered))
    lines.append("")
    ordered = _ordered_sequence(selected)
    lines.extend(_render_items(ordered, total, filtered=filtered))
    return "\n".join(lines).rstrip() + "\n"


def certified_text(analysis: Analysis) -> str:
    """已认证清单：语义与旧实现保持一致。"""

    return f"{analysis.period_start:%Y-%m-%d} 已认证，没有待审项。\n"
