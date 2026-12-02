"""`query mismatches`：查出跨账户资产转移两侧预算科目不一致的记录。

需求「查询」第 1 条：A 账户支出 1000 拆成「储蓄 300、基金 200、生活费 500」，
B 账户收入 1000 却拆成「储蓄 500、基金 300、生活费 200」，两边总额相等但
预算科目向量不同。这类记录由引擎写入 `Analysis.transfer_mismatches`，本模块
只负责筛选和呈现，不重新计算。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..audit import pending_text
from ..errors import InputError
from ..model import Analysis, Slice, TransferMismatch
from .common import compute_until, is_pending, parse_range_end, parse_range_start


@dataclass(frozen=True)
class MismatchRow:
    """一条用途不一致的资产转移，保留原始分录位置。"""

    date: date
    from_account: str
    to_account: str
    currency: str
    amount: Decimal
    from_slices: tuple[Slice, ...]
    to_slices: tuple[Slice, ...]
    source: str


@dataclass(frozen=True)
class MismatchResult:
    """一次错配查询的结果。"""

    start: date
    end: date
    rows: tuple[MismatchRow, ...]


def _matches_account(mismatch: TransferMismatch, account: str | None) -> bool:
    if account is None:
        return True
    return account in {mismatch.from_account, mismatch.to_account}


def query_mismatches(
    config_path: Path,
    *,
    from_text: str | None = None,
    to_text: str | None = None,
    account: str | None = None,
) -> MismatchResult | Analysis:
    """查询区间内两侧预算科目不一致的资产转移；待审时返回 `Analysis`。"""

    end = parse_range_end(to_text) if to_text is not None else date.today()
    start = (
        parse_range_start(from_text)
        if from_text is not None
        else date(end.year, 1, 1)
    )
    if start > end:
        raise InputError("`--from` 不能晚于 `--to`")
    analysis = compute_until(config_path, end, collect_all=True)
    if is_pending(analysis):
        return analysis

    rows = tuple(
        MismatchRow(
            date=item.date,
            from_account=item.from_account,
            to_account=item.to_account,
            currency=item.currency,
            amount=item.amount,
            from_slices=item.from_slices,
            to_slices=item.to_slices,
            source=str(item.source),
        )
        for item in analysis.transfer_mismatches
        if start <= item.date <= end and _matches_account(item, account)
    )
    return MismatchResult(start=start, end=end, rows=rows)


def _money(value: Decimal) -> str:
    return format(value, "f")


def _slice_text(slices: tuple[Slice, ...]) -> str:
    return "，".join(f"{item.name} {_money(item.amount)}" for item in slices)


def render_mismatches_text(result: MismatchResult) -> str:
    """把错配查询渲染成文本。"""

    lines = [
        f"预算科目不一致的资产转移"
        f"（{result.start:%Y-%m-%d} ~ {result.end:%Y-%m-%d}，共 {len(result.rows)} 笔）",
        "",
    ]
    if not result.rows:
        lines.append("（没有发现两侧预算科目不一致的资产转移）")
        return "\n".join(lines) + "\n"
    for index, row in enumerate(result.rows, start=1):
        lines.append(f"{index}. {row.date:%Y-%m-%d}  {row.from_account} → {row.to_account}")
        lines.append(f"   金额：{_money(row.amount)} {row.currency}")
        lines.append(f"   转出预算科目：{_slice_text(row.from_slices)}")
        lines.append(f"   转入预算科目：{_slice_text(row.to_slices)}")
        lines.append(f"   来源：{row.source}")
        lines.append(
            "   说明：这是真实发生的用途变更，不是记账错误；如需让两侧一致，"
            "请修改账本里的 fund 切片，程序不会自动摊平。"
        )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def mismatches_to_dict(result: MismatchResult) -> dict:
    """稳定的 JSON 结构；金额是十进制字符串。"""

    return {
        "start": result.start.isoformat(),
        "end": result.end.isoformat(),
        "total": len(result.rows),
        "rows": [
            {
                "date": row.date.isoformat(),
                "from_account": row.from_account,
                "to_account": row.to_account,
                "currency": row.currency,
                "amount": _money(row.amount),
                "from_slices": [
                    {"subject": item.name, "amount": _money(item.amount)}
                    for item in row.from_slices
                ],
                "to_slices": [
                    {"subject": item.name, "amount": _money(item.amount)}
                    for item in row.to_slices
                ],
                "source": row.source,
            }
            for row in result.rows
        ],
    }


def run_mismatches_query(
    config_path: Path,
    *,
    from_text: str | None,
    to_text: str | None,
    account: str | None,
    output_format: str,
) -> int:
    """CLI 入口：返回退出码。"""

    if output_format not in {"text", "json"}:
        raise InputError("`--format` 只能是 text 或 json")
    result = query_mismatches(
        config_path,
        from_text=from_text,
        to_text=to_text,
        account=account,
    )
    if isinstance(result, Analysis):
        print(pending_text(result), end="")
        return 1
    if output_format == "json":
        print(json.dumps(mismatches_to_dict(result), ensure_ascii=False, indent=2))
    else:
        print(render_mismatches_text(result), end="")
    return 0
