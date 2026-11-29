"""周期与限额目标的纯函数。"""

from dataclasses import dataclass
from datetime import date, timedelta

from .model import Plan, Target


@dataclass(frozen=True)
class CapPeriod:
    """一个限额周期；end 为 None 表示还没结束。"""

    start: date
    end: date | None


def cap_at(plan: Plan, as_of: date) -> CapPeriod | None:
    """返回截止日所在的限额周期；没有日期键时返回 None。"""

    date_rules = [rule for rule in plan.rules if not rule.is_month]
    prior = [rule for rule in date_rules if rule.date <= as_of]
    if not prior:
        return None
    start_rule = prior[-1]
    next_rule = next(
        (rule for rule in date_rules if rule.date > start_rule.date),
        None,
    )
    end = next_rule.date - timedelta(days=1) if next_rule is not None else None
    return CapPeriod(start=start_rule.date, end=end)


def cycle_at(plan: Plan, start: date) -> CapPeriod | None:
    """按指定的日期键返回一个发薪周期；没有这个键时返回 None。"""

    date_rules = [rule for rule in plan.rules if not rule.is_month]
    rule = next((item for item in date_rules if item.date == start), None)
    if rule is None:
        return None
    next_rule = next((item for item in date_rules if item.date > start), None)
    end = next_rule.date - timedelta(days=1) if next_rule is not None else None
    return CapPeriod(start=start, end=end)


def expense_targets(plan: Plan, cap_start: date) -> dict[str, Target]:
    """到某个周期起点为止，逐科目继承下来的消费上限。"""

    result: dict[str, Target] = {}
    for rule in plan.rules:
        if rule.is_month or rule.date > cap_start:
            continue
        result.update(rule.expense)
    return result


def allocation_targets(plan: Plan, year: int, month: int) -> dict[str, Target]:
    """某个自然月逐科目继承下来的增值目标。"""

    result: dict[str, Target] = {}
    for rule in plan.rules:
        if (rule.date.year, rule.date.month) > (year, month):
            continue
        result.update(rule.allocation)
    return result
