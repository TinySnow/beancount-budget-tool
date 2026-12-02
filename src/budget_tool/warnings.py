"""报告警告与修复建议。

超支（某用途余额为负）属于**报告警告**，不是待审：账本本身是认证的，
只是钱不够。这里按需求「待审提示与修复建议」第 3 条生成四段式建议：

- 问题：交易前余额、本次支出、缺口；
- 证据：账本 `文件:行号` 和交易摘要；
- 可划转：同账户其他用途的可用余额（按余额从大到小），以及其他账户同名用途；
- 怎么改：至少一个精确到分的划转方案，程序不替用户选择；
- 影响：对相关用途增值目标的影响；
- 排序：划拨必须排在出问题交易之前，同一天用 `budget-order`；
- 改完预期：补足后警告消失；
- 可粘贴片段：方案 A 的 Beancount 虚拟调拨片段。

所有余额都取交易前快照，不用月末余额或未来交易。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from .model import Analysis, BalanceWarning, LimitRow


def _money(value: Decimal) -> str:
    """建议文本的金额显示：至少两位小数，去掉多余的尾随零。

    不四舍五入：数据本身有 3、4 位小数时原样保留，只清理 `611.5900`
    这种尾随零，保证用户复制片段时金额不变。
    """

    text = format(value, "f")
    if "." not in text:
        return text + ".00"
    whole, fraction = text.split(".", 1)
    fraction = fraction.rstrip("0")
    if len(fraction) < 2:
        fraction += "0" * (2 - len(fraction))
    return f"{whole}.{fraction}"


def _slice_total(items: tuple[tuple[str, Decimal], ...]) -> Decimal:
    return sum((amount for _name, amount in items), Decimal("0"))


def _greedy(
    gap: Decimal, sources: tuple[tuple[str, Decimal], ...]
) -> list[tuple[str, Decimal]]:
    """从余额最大的用途开始补足缺口，返回精确到分的划转方案。"""

    remaining = gap
    plan: list[tuple[str, Decimal]] = []
    for name, amount in sources:
        if remaining <= 0:
            break
        take = min(amount, remaining)
        if take > 0:
            plan.append((name, take))
            remaining -= take
    return plan


@dataclass(frozen=True)
class WarningAdvice:
    """一条警告的完整建议，渲染时按行输出。"""

    kind: str
    title: str
    lines: tuple[str, ...]


def _allocation_impact(
    analysis: Analysis, subject: str, amount: Decimal, month: str
) -> str | None:
    """说明划转会对该用途本月增值目标造成什么影响。"""

    for row in analysis.allocations:
        if row.subject != subject or row.month != month:
            continue
        after = row.actual - amount
        if row.plan is None:
            return f"{subject} 本月没有设增值目标；净划拨会变成 {_money(after)}"
        difference = after - row.plan
        status = "达标" if difference >= 0 else "不达标"
        return (
            f"{subject} 本月增值目标 {_money(row.plan)}；"
            f"划出 {_money(amount)} 后净划拨 {_money(after)}，"
            f"差 {_money(difference)}（{status}）"
        )
    return f"{subject} 本月没有目标行，划出 {_money(amount)} 后无法计算目标影响"


def _snippet(
    warning: BalanceWarning,
    plan: list[tuple[str, Decimal]],
    total: Decimal,
) -> str:
    """生成方案 A 的虚拟调拨 Beancount 片段。"""

    day = warning.date - timedelta(days=1)
    note = ""
    if day < date(2000, 1, 1):
        day = warning.date
    if day == warning.date:
        note = "  budget-order: -1\n"
    lines = [
        f'{day:%Y-%m-%d} * "虚拟账务" "补足 {warning.subject}（方案 A）"',
    ]
    if note:
        lines.append(note.rstrip("\n"))
    for source, amount in plan:
        lines.append(f"  {warning.account} {-amount} {warning.currency}")
        lines.append(f'    fund: "{source}"')
    lines.append(f"  {warning.account} {total} {warning.currency}")
    lines.append(f'    fund: "{warning.subject}"')
    return "\n".join(lines)


def _balance_warning_advice(
    analysis: Analysis, warning: BalanceWarning
) -> WarningAdvice:
    """把一条负余额警告展开成四段式建议。"""

    spent = -warning.change if warning.change < 0 else warning.change
    month = f"{warning.date:%Y-%m}"
    lines = [
        (
            f"问题：{warning.subject} 交易前余额 {_money(warning.before)}，"
            f"本次支出 {_money(spent)}，缺口 {_money(warning.gap)}"
        ),
        f"证据：{warning.source}（{warning.description}）",
        (
            f"交易前同账户可用："
            + (
                "、".join(f"{name} {_money(amount)}" for name, amount in warning.same_account)
                if warning.same_account
                else "（没有其他可用用途）"
            )
        ),
    ]
    if warning.other_accounts:
        lines.append(
            "交易前其他账户同名用途："
            + "、".join(
                f"{account} {_money(amount)}"
                for account, amount in warning.other_accounts
            )
            + "（不同实际科目，需要真实转账）"
        )

    plan = _greedy(warning.gap, warning.same_account)
    same_total = _slice_total(warning.same_account)
    other_total = _slice_total(warning.other_accounts)
    lines.append("怎么改（任选，程序不替你选）：")
    if plan:
        detail = " + ".join(f"{name} {_money(amount)}" for name, amount in plan)
        lines.append(
            f"  A. {detail} = {_money(sum((a for _n, a in plan), Decimal('0')))}"
            f" → {warning.subject} 回到 "
            f"{_money(warning.after + sum((a for _n, a in plan), Decimal('0')))}"
        )
        # 方案 B：如果最大单一来源就够，给出只转一笔的写法。
        largest = warning.same_account[0]
        if largest[1] >= warning.gap and len(plan) > 1:
            lines.append(
                f"  B. 只转 {largest[0]} {_money(largest[1])} → 缺口归零，"
                f"多转 {_money(largest[1] - warning.gap)} 留在 {warning.subject}"
            )
    if same_total < warning.gap:
        short = warning.gap - same_total
        if other_total > 0:
            lines.append(
                f"  C. 同账户全部 {_money(same_total)} 仍缺 {_money(short)}；"
                f"其他账户同名用途合计 {_money(other_total)}，需要真实转账到 "
                f"{warning.account}（不是同账户虚拟调拨）"
            )
        lines.append(
            f"  当前账本内同账户没有足够余额：该账户合计只有 {_money(same_total)}，"
            f"缺 {_money(short)}；建议补收入 {_money(short)} 或减少消费 {_money(short)}"
        )
    for name, amount in plan:
        impact = _allocation_impact(analysis, name, amount, month)
        if impact:
            lines.append(f"  影响：{impact}")
    lines.append(
        f"排序：以上划拨必须排在 {warning.date:%Y-%m-%d} 这笔支出之前；"
        "只能写同一天时，用 `budget-order` 指定先后"
    )
    lines.append(
        "改完预期：补足后这条警告消失；该交易本来就是认证的，不需要重新审批"
    )
    total = sum((amount for _name, amount in plan), Decimal("0"))
    lines.append("可粘贴片段（方案 A）：")
    lines.extend(_snippet(warning, plan, total).splitlines())
    return WarningAdvice(
        kind="balance",
        title=f"负余额：{warning.account} / {warning.subject} / {warning.currency}",
        lines=tuple(lines),
    )


def _limit_advice(analysis: Analysis, row: LimitRow) -> WarningAdvice:
    """限额超支：说明超支并给出减少消费或调计划的建议。"""

    overspend = row.overspend
    lines = [
        (
            f"问题：{row.subject} 计划上限 {_money(row.plan or Decimal('0'))}，"
            f"本期已花 {_money(row.spent)}，超支 {_money(overspend)}"
        ),
        f"证据：本期消费明细见【本期消费】；限额周期 {_cap_text(analysis)}",
        (
            f"怎么改（任选）：A. 本周期剩余时间至少再少花 {_money(overspend)}；"
            f"B. 直接改 budget.yml 当前周期 `expense_targets.{row.subject}`，"
            f"把上限调到 ≥ {_money(row.spent)}（只改计划，不移动资金）"
        ),
        (
            "改完预期：超支消失后警告消失；调计划不会补钱，账本余额不动"
        ),
    ]
    return WarningAdvice(
        kind="limit", title=f"限额超支：{row.subject}", lines=tuple(lines)
    )


def _cash_shortfall_advice(analysis: Analysis, row: LimitRow) -> WarningAdvice:
    """理论剩余还在、但现金不足：给出补现金建议。"""

    lines = [
        (
            f"问题：{row.subject} 理论剩余 {_money(row.theoretical or Decimal('0'))}，"
            f"但实际可支付现金只有 {_money(row.actual)}，现金缺口 "
            f"{_money(row.cash_shortfall)}"
        ),
        f"证据：限额周期 {_cap_text(analysis)}；实际剩余取 DEBS 可支付现金",
        (
            f"怎么改：从其他用途划入 {_money(row.cash_shortfall)} 到承担该科目的"
            "可支付账户，或减少本周期消费；划拨必须排在本期消费之前"
        ),
        "改完预期：现金补足后“最多可花”会回到理论剩余",
    ]
    return WarningAdvice(
        kind="cash", title=f"现金缺口：{row.subject}", lines=tuple(lines)
    )


def _cap_text(analysis: Analysis) -> str:
    if analysis.cap is None:
        return "未开始"
    if analysis.cap.end is None:
        return f"{analysis.cap.start:%Y-%m-%d} ~ 未结束"
    return f"{analysis.cap.start:%Y-%m-%d} ~ {analysis.cap.end:%Y-%m-%d}"


def _final_negative_advice(analysis: Analysis) -> list[WarningAdvice]:
    """期末仍为负、但没有对应交易级警告的用途（例如期初就是负的）。"""

    covered = {(item.account, item.subject, item.currency) for item in analysis.warnings}
    result: list[WarningAdvice] = []
    for row in analysis.balances:
        if row.amount >= 0:
            continue
        if (row.account, row.subject, row.currency) in covered:
            continue
        result.append(
            WarningAdvice(
                kind="balance",
                title=f"负余额：{row.account} / {row.subject} / {row.currency}",
                lines=(
                    f"问题：{row.subject} 期末余额 {_money(row.amount)}，为负数",
                    "证据：本期没有找到把它花成负数的单笔交易（可能来自期初或前序结转）",
                    "怎么改：从同账户其他用途划入资金，或补收入；程序不替你决定",
                    "改完预期：补足后余额回到非负",
                ),
            )
        )
    return result


def build_advice(analysis: Analysis) -> tuple[WarningAdvice, ...]:
    """汇总报告警告：交易级负余额、限额超支、现金缺口和期末负余额。"""

    advice: list[WarningAdvice] = [
        _balance_warning_advice(analysis, warning) for warning in analysis.warnings
    ]
    for row in analysis.limits:
        if row.overspend:
            advice.append(_limit_advice(analysis, row))
        if row.cash_shortfall:
            advice.append(_cash_shortfall_advice(analysis, row))
    advice.extend(_final_negative_advice(analysis))
    return tuple(advice)


def warning_count(analysis: Analysis) -> int:
    """报告总览里的警告数量。"""

    return len(build_advice(analysis))


def render_warnings(analysis: Analysis) -> list[str]:
    """渲染【警告】分区；没有警告时返回空列表。"""

    advice = build_advice(analysis)
    if not advice:
        return []
    lines: list[str] = []
    for index, item in enumerate(advice, start=1):
        lines.append(f"{index}. {item.title}")
        for text in item.lines:
            lines.append(f"   {text}")
        lines.append("")
    if lines and lines[-1] == "":
        lines.pop()
    return lines
