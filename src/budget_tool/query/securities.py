"""`query securities`：按证券代码、账户、成本批次查买卖与剩余持仓。

数据来自 `engine.compute(security_trace=...)` 记录的成本批次事件，和报告
使用同一套证券计算；不在查询里重跑 FIFO，也不自己猜测成本批次。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..audit import pending_text
from ..config import load_config
from ..errors import InputError
from ..model import Analysis, SecurityLotEvent
from .common import compute_until, is_pending, parse_range_end, parse_range_start


@dataclass(frozen=True)
class LotFlowRow:
    """一笔成本批次变动，保留账本来源。"""

    date: date
    kind: str
    account: str
    symbol: str
    fund: str
    currency: str
    quantity: Decimal
    cost_unit: Decimal
    cost_total: Decimal
    lot_date: date
    price_unit: Decimal | None
    proceeds: Decimal | None
    fee: Decimal
    realized: Decimal
    source: str
    description: str


@dataclass(frozen=True)
class RemainingLotRow:
    """截止日仍持有的某个成本批次。"""

    account: str
    symbol: str
    fund: str
    currency: str
    lot_date: date
    cost_unit: Decimal
    quantity: Decimal
    cost_total: Decimal


@dataclass(frozen=True)
class RealizedRow:
    """按证券、账户、用途汇总的已实现盈亏。"""

    account: str
    symbol: str
    fund: str
    currency: str
    amount: Decimal
    fee: Decimal


@dataclass(frozen=True)
class SecurityQueryResult:
    """一次证券批次查询的结果。"""

    start: date
    end: date
    symbol: str | None
    account: str | None
    events: tuple[LotFlowRow, ...]
    remaining: tuple[RemainingLotRow, ...]
    realized: tuple[RealizedRow, ...]
    total_fee: Decimal


_LOT_ADD_KINDS = {"buy", "split_in", "conversion_buy"}
_LOT_REMOVE_KINDS = {"sell", "split_out", "conversion_maturity"}


def _event_matches(
    event: SecurityLotEvent,
    symbol: str | None,
    account: str | None,
) -> bool:
    return (
        (symbol is None or event.symbol == symbol)
        and (account is None or event.account == account)
    )


def query_securities(
    config_path: Path,
    *,
    symbol: str | None = None,
    account: str | None = None,
    from_text: str | None = None,
    to_text: str | None = None,
) -> SecurityQueryResult | Analysis:
    """查询证券批次流水、剩余持仓成本和已实现盈亏。"""

    config = load_config(config_path)
    end = parse_range_end(to_text) if to_text is not None else date.today()
    start = (
        parse_range_start(from_text)
        if from_text is not None
        else config.cutover
    )
    if start > end:
        raise InputError("`--from` 不能晚于 `--to`")

    events: list[SecurityLotEvent] = []
    analysis = compute_until(
        config_path, end, collect_all=True, security_trace=events
    )
    if is_pending(analysis):
        return analysis

    filtered = [
        event for event in events if _event_matches(event, symbol, account)
    ]

    # 用全部事件重建截止日的剩余批次；不能只看区间内事件。
    lots: dict[
        tuple[str, str, str, str, date, Decimal], list[Decimal]
    ] = {}
    for event in filtered:
        key = (
            event.account,
            event.symbol,
            event.fund,
            event.currency,
            event.lot_date,
            event.cost_unit,
        )
        if event.kind in _LOT_ADD_KINDS:
            item = lots.setdefault(key, [Decimal("0"), Decimal("0")])
            item[0] += event.quantity
            item[1] += event.cost_total
        elif event.kind in _LOT_REMOVE_KINDS:
            item = lots.setdefault(key, [Decimal("0"), Decimal("0")])
            item[0] -= abs(event.quantity)
            item[1] -= event.cost_total

    remaining = tuple(
        RemainingLotRow(
            account=key[0],
            symbol=key[1],
            fund=key[2],
            currency=key[3],
            lot_date=key[4],
            cost_unit=key[5],
            quantity=values[0],
            cost_total=values[1],
        )
        for key, values in sorted(lots.items())
        if values[0] != 0 or values[1] != 0
    )

    period_events = [
        event for event in filtered if start <= event.date <= end
    ]
    realized_totals: dict[tuple[str, str, str, str], list[Decimal]] = {}
    total_fee = Decimal("0")
    for event in period_events:
        total_fee += event.fee
        if event.realized == 0:
            continue
        key = (event.account, event.symbol, event.fund, event.currency)
        values = realized_totals.setdefault(key, [Decimal("0"), Decimal("0")])
        values[0] += event.realized
        values[1] += event.fee
    realized = tuple(
        RealizedRow(
            account=key[0],
            symbol=key[1],
            fund=key[2],
            currency=key[3],
            amount=values[0],
            fee=values[1],
        )
        for key, values in sorted(realized_totals.items())
    )

    return SecurityQueryResult(
        start=start,
        end=end,
        symbol=symbol,
        account=account,
        events=tuple(
            LotFlowRow(
                date=event.date,
                kind=event.kind,
                account=event.account,
                symbol=event.symbol,
                fund=event.fund,
                currency=event.currency,
                quantity=event.quantity,
                cost_unit=event.cost_unit,
                cost_total=event.cost_total,
                lot_date=event.lot_date,
                price_unit=event.price_unit,
                proceeds=event.proceeds,
                fee=event.fee,
                realized=event.realized,
                source=str(event.source) if event.source is not None else "—",
                description=event.description,
            )
            for event in period_events
        ),
        remaining=remaining,
        realized=realized,
        total_fee=total_fee,
    )


def _money(value: Decimal | None) -> str:
    if value is None:
        return "—"
    return format(value, "f")


def render_securities_text(result: SecurityQueryResult) -> str:
    """把证券批次查询渲染成文本。"""

    title = result.symbol or "全部证券"
    lines = [
        f"证券批次流水「{title}」"
        f"（{result.start:%Y-%m-%d} ~ {result.end:%Y-%m-%d}）",
        "",
        "【批次流水】",
    ]
    if result.events:
        for row in result.events:
            lines.append(
                f"  {row.date:%Y-%m-%d}  {row.kind}  {row.symbol}  "
                f"{row.account} / {row.fund}"
            )
            lines.append(
                f"    数量 {_money(row.quantity)}  成本单价 {_money(row.cost_unit)}  "
                f"成本合计 {_money(row.cost_total)}  成本日期 {row.lot_date:%Y-%m-%d}  "
                f"成交价 {_money(row.price_unit)}  实收 {_money(row.proceeds)}  "
                f"费用 {_money(row.fee)}  盈亏 {_money(row.realized)}"
            )
            lines.append(f"    来源：{row.source}  {row.description}")
    else:
        lines.append("  （区间内没有批次变动）")

    lines.extend(["", "【剩余持仓（按成本）】"])
    if result.remaining:
        lines.append("  账户  商品  用途  成本日期  数量  成本单价  成本合计")
        for row in result.remaining:
            lines.append(
                f"  {row.account}  {row.symbol}  {row.fund}  "
                f"{row.lot_date:%Y-%m-%d}  {_money(row.quantity)}  "
                f"{_money(row.cost_unit)}  {_money(row.cost_total)} {row.currency}"
            )
    else:
        lines.append("  （无持仓）")

    lines.extend(["", "【已实现盈亏】"])
    if result.realized:
        lines.append("  账户  商品  用途  已实现盈亏  费用")
        for row in result.realized:
            lines.append(
                f"  {row.account}  {row.symbol}  {row.fund}  "
                f"{_money(row.amount)}  {_money(row.fee)} {row.currency}"
            )
    else:
        lines.append("  （区间内没有已实现盈亏）")
    lines.append(f"  本期手续费合计：{_money(result.total_fee)}")
    return "\n".join(lines) + "\n"


def securities_to_dict(result: SecurityQueryResult) -> dict:
    """稳定的 JSON 结构；金额是十进制字符串。"""

    return {
        "start": result.start.isoformat(),
        "end": result.end.isoformat(),
        "symbol": result.symbol,
        "account": result.account,
        "events": [
            {
                "date": row.date.isoformat(),
                "kind": row.kind,
                "account": row.account,
                "symbol": row.symbol,
                "fund": row.fund,
                "currency": row.currency,
                "quantity": _money(row.quantity),
                "cost_unit": _money(row.cost_unit),
                "cost_total": _money(row.cost_total),
                "lot_date": row.lot_date.isoformat(),
                "price_unit": _money(row.price_unit),
                "proceeds": _money(row.proceeds),
                "fee": _money(row.fee),
                "realized": _money(row.realized),
                "source": row.source,
                "description": row.description,
            }
            for row in result.events
        ],
        "remaining": [
            {
                "account": row.account,
                "symbol": row.symbol,
                "fund": row.fund,
                "currency": row.currency,
                "lot_date": row.lot_date.isoformat(),
                "quantity": _money(row.quantity),
                "cost_unit": _money(row.cost_unit),
                "cost_total": _money(row.cost_total),
            }
            for row in result.remaining
        ],
        "realized": [
            {
                "account": row.account,
                "symbol": row.symbol,
                "fund": row.fund,
                "currency": row.currency,
                "amount": _money(row.amount),
                "fee": _money(row.fee),
            }
            for row in result.realized
        ],
        "total_fee": _money(result.total_fee),
    }


def run_securities_query(
    config_path: Path,
    *,
    symbol: str | None,
    account: str | None,
    from_text: str | None,
    to_text: str | None,
    output_format: str,
) -> int:
    """CLI 入口：返回退出码。"""

    if output_format not in {"text", "json"}:
        raise InputError("`--format` 只能是 text 或 json")
    result = query_securities(
        config_path,
        symbol=symbol,
        account=account,
        from_text=from_text,
        to_text=to_text,
    )
    if isinstance(result, Analysis):
        print(pending_text(result), end="")
        return 1
    if output_format == "json":
        print(json.dumps(securities_to_dict(result), ensure_ascii=False, indent=2))
    else:
        print(render_securities_text(result), end="")
    return 0
