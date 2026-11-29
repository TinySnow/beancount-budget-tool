"""待审清单的文本化，供 CLI 和 TUI 共用。"""

from .model import Analysis, Issue


def _location(issue: Issue) -> str:
    if issue.at is None:
        return "未知位置"
    return str(issue.at)


def issue_text(issue: Issue) -> list[str]:
    return [
        f"[{issue.code}]",
        f"  文件：{_location(issue)}",
        f"  问题：{issue.problem}",
        f"  怎么改：{issue.fix}",
        *[f"  {line}" for line in issue.details],
    ]


def pending_text(analysis: Analysis) -> str:
    lines = [
        f"{analysis.period_start:%Y-%m-%d} 待审（{len(analysis.issues)} 条）",
        "",
    ]
    for index, issue in enumerate(analysis.issues, start=1):
        lines.append(f"{index}. [{issue.code}] {_location(issue)}")
        lines.append(f"   问题：{issue.problem}")
        lines.append(f"   怎么改：{issue.fix}")
        for detail in issue.details:
            lines.append(f"   {detail}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def certified_text(analysis: Analysis) -> str:
    return f"{analysis.period_start:%Y-%m-%d} 已认证，没有待审项。\n"
