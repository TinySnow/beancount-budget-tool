"""查询模块共用的日期解析、快照计算和待审闸门。

所有查询都必须复用 `engine.compute`，不允许各自重新遍历账本或另写一套
余额公式；本模块只收拢这些重复的入口逻辑。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from ..engine import compute
from ..errors import InputError
from ..model import Analysis


def parse_day(value: str, *, field: str = "日期") -> date:
    """解析严格的 YYYY-MM-DD 日期；不接受月份简写。"""

    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError) as exc:
        raise InputError(f"`{field}` 必须是 YYYY-MM-DD：{value}") from exc


def parse_range_start(value: str) -> date:
    """解析查询区间起点，支持 YYYY-MM 和 YYYY-MM-DD。"""

    if len(value) == 7:
        try:
            year, month = (int(part) for part in value.split("-", 1))
            return date(year, month, 1)
        except (ValueError, TypeError) as exc:
            raise InputError(f"`--from` 必须是 YYYY-MM 或 YYYY-MM-DD：{value}") from exc
    return parse_day(value, field="--from")


def parse_range_end(value: str) -> date:
    """解析查询区间终点；YYYY-MM 取该月最后一天。"""

    from calendar import monthrange

    if len(value) == 7:
        start = parse_range_start(value)
        return date(start.year, start.month, monthrange(start.year, start.month)[1])
    return parse_day(value, field="--to")


def month_of(day: date) -> str:
    """返回日期所在自然月的 YYYY-MM。"""

    return f"{day:%Y-%m}"


def compute_until(
    config_path: Path,
    as_of: date,
    *,
    collect_all: bool = True,
    trace=None,
    flow_trace=None,
    security_trace=None,
) -> Analysis:
    """把统计截止日固定到 `as_of` 计算一次。

    统一走 `compute` 的 `as_of_date`，因此账本只会读到该日期为止，不能用
    未来交易回填，也不会出现查询和报告两套口径。
    """

    return compute(
        config_path,
        month_of(as_of),
        as_of_date=as_of.isoformat(),
        collect_all=collect_all,
        trace=trace,
        flow_trace=flow_trace,
        security_trace=security_trace,
    )


def is_pending(analysis: Analysis) -> bool:
    """判断这次计算是否待审；待审时调用方不得输出任何数字。"""

    return analysis.status != "certified"
