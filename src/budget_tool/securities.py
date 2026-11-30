"""证券买入、卖出、拆分和现金腿分配。"""

from __future__ import annotations


from collections import defaultdict
from datetime import date
from decimal import Decimal

from .diagnostics import _money_text
from .errors import RuleError
from .ledger import Transaction
from .legs import Leg, _account_kind, _add, _full, _signed
from .model import FlowEvent
from .state import EngineState


def _security_fund(config, leg: Leg) -> str:
    if leg.explicit is not None:
        if len(leg.explicit) != 1 or leg.explicit[0].name == "-":
            raise RuleError(
                "SECURITIES_FUND_UNSUPPORTED",
                "证券分录当前只支持单一用途",
                "把证券交易拆成多笔",
            )
        return leg.explicit[0].name
    rule = config.accounts.get(leg.account)
    fund = rule.fund if rule is not None else None
    if fund is None:
        raise RuleError(
            "SECURITIES_FUND_MISSING",
            "证券分录没有用途",
            "给证券账户配默认 fund，或在证券分录下显式写 fund",
        )
    return fund


def _security_lot_details(
    holdings: dict[tuple[str, str, str, str, date, Decimal], tuple[Decimal, Decimal]],
    account: str,
    symbol: str,
) -> tuple[str, ...]:
    lines = ["交易前现有证券持仓："]
    matches = [
        (key, value)
        for key, value in holdings.items()
        if key[0] == account and key[1] == symbol and value[0] != 0
    ]
    if not matches:
        lines.append("  （无持仓）")
    for (key_account, key_symbol, fund, currency, cost_date, cost_number), (
        quantity,
        cost,
    ) in sorted(matches):
        lines.append(
            f"  {fund}  {cost_date:%Y-%m-%d}  成本 {_money_text(cost_number)} "
            f"× {_money_text(quantity)}  合计 {_money_text(cost)} {currency}"
        )
    lines.append("请检查卖出 fund 是否和买入时的 fund 一致。")
    return tuple(lines)


def _apply_security_split(
    security_legs: list[Leg],
    transaction: Transaction,
    config,
    state: EngineState,
) -> tuple[Decimal, Decimal]:
    """基金份额拆分：只改数量和单位成本，现金流为零。"""

    holdings = state.holdings
    negatives = [leg for leg in security_legs if leg.number < 0]
    positives = [leg for leg in security_legs if leg.number > 0]
    if len(negatives) != 1 or len(positives) != 1:
        raise RuleError(
            "SECURITIES_SPLIT_UNSUPPORTED",
            "证券拆分必须一腿减少、一腿增加",
            "检查拆分交易的两条证券分录",
        )
    old, new = negatives[0], positives[0]
    if old.account != new.account or old.currency != new.currency:
        raise RuleError(
            "SECURITIES_SPLIT_UNSUPPORTED",
            "拆分两侧必须是同一证券账户、同一代码",
            "检查证券账户和代码",
        )
    old_fund = _security_fund(config, old)
    new_fund = _security_fund(config, new)
    if old_fund != new_fund:
        raise RuleError(
            "SECURITIES_FUND_MISMATCH",
            "拆分两侧用途不一致",
            "两边写成同一个 fund",
        )
    for leg in (old, new):
        if leg.cost_number is None or leg.cost_currency is None:
            raise RuleError(
                "SECURITIES_COST_MISSING",
                "拆分分录没有成本",
                "两侧都写 `{单位成本 CNY}`",
            )
    old_signed_cost = old.cost_number * old.number
    new_signed_cost = new.cost_number * new.number
    if old_signed_cost + new_signed_cost != 0:
        raise RuleError(
            "SECURITIES_SPLIT_COST_MISMATCH",
            "拆分前后总成本不一致",
            f"减少成本 {old_signed_cost}，增加成本 {new_signed_cost}",
        )
    old_cost = abs(old_signed_cost)
    new_cost = abs(new_signed_cost)
    old_key = (
        old.account,
        old.currency,
        old_fund,
        old.cost_currency,
        old.cost_date or transaction.date,
        old.cost_number,
    )
    old_quantity, old_total = holdings.get(old_key, (Decimal("0"), Decimal("0")))
    if old_quantity < abs(old.number):
        raise RuleError(
            "SECURITIES_LOT_MISSING",
            "拆分的旧成本批次不存在或数量不足",
            "检查旧成本日期和成本价",
            details=_security_lot_details(
                holdings, old.account, old.currency
            ),
        )
    remaining = old_quantity - abs(old.number)
    if remaining == 0:
        holdings.pop(old_key, None)
    else:
        holdings[old_key] = (remaining, old_total - abs(old_cost))
    new_key = (
        new.account,
        new.currency,
        new_fund,
        new.cost_currency,
        new.cost_date or transaction.date,
        new.cost_number,
    )
    q, c = holdings.get(new_key, (Decimal("0"), Decimal("0")))
    holdings[new_key] = (q + abs(new.number), c + abs(new_cost))
    return Decimal("0"), Decimal("0")


def _allocate(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """按权重拆分金额；最后一份吃余数，保证合计精确。"""

    if not weights:
        return []
    weight_total = sum(weights, Decimal("0"))
    if weight_total == 0:
        return [total, *([Decimal("0")] * (len(weights) - 1))]
    parts: list[Decimal] = []
    remaining = total
    for weight in weights[:-1]:
        part = (total * weight / weight_total).quantize(Decimal("0.00000001"))
        parts.append(part)
        remaining -= part
    parts.append(remaining)
    return parts


def _cash_entries(
    cash_legs: list[Leg],
    inferred: dict[str, Decimal],
    default_fund: str | None,
) -> list[tuple[str, str, str, Decimal]]:
    """把现金腿展开为账户/币种/用途/金额。

    显式 fund 切片优先；没写 fund 的现金腿走该现金账户的默认用途，
    不再按“余额最大的证券来源”猜。
    """

    if default_fund is None and len(inferred) == 1:
        default_fund = next(iter(inferred))
    entries: list[tuple[str, str, str, Decimal]] = []
    for leg in cash_legs:
        amount = abs(leg.number)
        if leg.explicit is not None:
            if sum((item.amount for item in leg.explicit), Decimal("0")) != amount:
                raise RuleError(
                    "SECURITIES_AMOUNT_MISMATCH",
                    "现金腿的用途金额合计不等于本腿金额",
                    "检查现金腿的 fund 切片金额",
                )
            for item in leg.explicit:
                entries.append((leg.account, leg.currency, item.name, item.amount))
            continue
        if default_fund is None:
            raise RuleError(
                "SECURITIES_FUND_MISSING",
                "现金腿没有写 fund，现金账户也没有默认 fund",
                "给现金账户配默认 fund，或在现金腿显式写 fund 切片",
            )
        entries.append((leg.account, leg.currency, default_fund, amount))
    return entries


def _apply_securities(
    legs: list[Leg],
    transaction: Transaction,
    config,
    state: EngineState,
) -> tuple[Decimal, Decimal]:
    """证券买入/卖出：按成本记持仓，支持同一笔交易混合资金来源。"""

    balances = state.balances
    actual = state.actual
    expenses = state.expenses
    tracking = state.tracking
    events = state.events
    allocation_events = state.allocation_events
    holdings = state.holdings
    realized = state.realized
    security_legs = [leg for leg in legs if _account_kind(config, leg.account) == "securities"]
    cash_legs = [
        leg
        for leg in legs
        if leg.root == "Assets" and _account_kind(config, leg.account) != "securities"
    ]
    fee_legs = [leg for leg in legs if leg.root == "Expenses"]
    income_legs = [leg for leg in legs if leg.root == "Income"]
    if len(security_legs) == 2 and not cash_legs and not fee_legs and not income_legs:
        return _apply_security_split(security_legs, transaction, config, state)
    if not cash_legs or not security_legs or any(
        leg.root not in {"Assets", "Expenses", "Income"} for leg in legs
    ):
        raise RuleError(
            "SECURITIES_SHAPE_UNSUPPORTED",
            "证券当前只支持至少一腿证券、一腿现金，可选手续费和盈亏",
            "把复杂的证券交易拆成买入/卖出/费用几笔",
        )

    security = security_legs[0]
    if any(leg.currency != config.currency or leg.account != cash_legs[0].account for leg in cash_legs):
        raise RuleError(
            "SECURITIES_CURRENCY_UNSUPPORTED",
            "证券现金腿当前只支持同一账户、报告币种",
            "把不同账户拆成多笔",
        )
    cash_rule = config.accounts.get(cash_legs[0].account)
    cash_default_fund = cash_rule.fund if cash_rule is not None else None
    if any(
        leg.account != security.account
        or leg.currency != security.currency
        or leg.cost_currency != security.cost_currency
        for leg in security_legs
    ):
        raise RuleError(
            "SECURITIES_SHAPE_UNSUPPORTED",
            "同一笔证券交易里的证券腿必须是同账户、同代码、同成本币种",
            "把不同证券或不同账户拆成多笔",
        )
    if security.cost_number is None or security.cost_currency != config.currency:
        raise RuleError(
            "SECURITIES_COST_MISSING",
            "证券分录没有报告币种成本",
            "用 `{成本价 CNY}` 写法记录证券成本",
        )
    if any(fee.currency != config.currency for fee in fee_legs):
        raise RuleError(
            "SECURITIES_CURRENCY_UNSUPPORTED",
            "证券费用当前只支持报告币种",
            "先只处理 CNY 费用",
        )

    direction = security.number > 0
    if any((leg.number > 0) != direction for leg in security_legs):
        raise RuleError(
            "SECURITIES_SHAPE_UNSUPPORTED",
            "同一笔证券交易的证券腿方向必须一致",
            "把买入和卖出拆开",
        )
    if any(leg.cost_number is None or leg.cost_currency != config.currency for leg in security_legs):
        raise RuleError(
            "SECURITIES_COST_MISSING",
            "证券分录没有报告币种成本",
            "每条证券腿都写 `{成本价 CNY}`",
        )
    funds = [_security_fund(config, leg) for leg in security_legs]
    prices = {leg.price_number for leg in security_legs if leg.price_number is not None}
    if len(prices) > 1:
        raise RuleError(
            "SECURITIES_PRICE_MISMATCH",
            "同一笔证券交易的成交价不一致",
            "把不同成交价拆成多笔",
        )
    price = next(iter(prices)) if prices else None
    if direction and (price is not None or income_legs):
        raise RuleError(
            "SECURITIES_SHAPE_UNSUPPORTED",
            "证券买入不应带卖出价或收益",
            "检查是否把卖出写成了买入",
        )
    if not direction and price is None and not income_legs:
        raise RuleError(
            "SECURITIES_PRICE_MISSING",
            "证券卖出没有成交价",
            "在证券分录上写 `@ 价格 CNY`",
        )

    fee_total = sum((fee.number for fee in fee_legs), Decimal("0"))
    fee_default = Decimal("0")
    for fee in fee_legs:
        fee_slices = fee.explicit or _full(config.expense_category, fee.number)
        for item, amount in zip(fee_slices, _signed(fee_slices, fee.number)):
            expenses[(item.name, fee.currency)] += amount
            events.append(FlowEvent(transaction.date, "expense", item.name, fee.currency, amount, transaction.source))
        for name in fee.tracking:
            tracking[(name, fee.currency)] += fee.number
            events.append(FlowEvent(transaction.date, "tracking", name, fee.currency, fee.number, transaction.source))
        if fee.explicit is None:
            fee_default += fee.number
    if fee_default != 0:
        events.append(
            FlowEvent(
                transaction.date,
                "expense_default",
                config.expense_category,
                config.currency,
                fee_default,
                transaction.source,
            )
        )

    quantities = [abs(leg.number) for leg in security_legs]
    costs = [leg.cost_number * quantity for leg, quantity in zip(security_legs, quantities)]
    total_cost = sum(costs, Decimal("0"))

    if direction:
        if any(leg.number >= 0 for leg in cash_legs):
            raise RuleError(
                "SECURITIES_AMOUNT_MISMATCH",
                "证券买入的现金腿必须是流出",
                "检查现金腿方向",
            )
        cash_out = -sum((leg.number for leg in cash_legs), Decimal("0"))
        if cash_out != total_cost + fee_total:
            raise RuleError(
                "SECURITIES_AMOUNT_MISMATCH",
                "证券现金支出和成本+手续费不相等",
                f"现金支出 {cash_out}，成本 {total_cost}，手续费 {fee_total}",
            )
        fee_parts = _allocate(fee_total, costs)
        inferred: dict[str, Decimal] = defaultdict(Decimal)
        for fund, cost, fee_part in zip(funds, costs, fee_parts):
            inferred[fund] += cost + fee_part
        entries = _cash_entries(cash_legs, inferred, cash_default_fund)
        if sum((amount for *_rest, amount in entries), Decimal("0")) != cash_out:
            raise RuleError(
                "SECURITIES_AMOUNT_MISMATCH",
                "现金腿的用途金额合计不等于现金支出",
                "检查现金腿的 fund 切片金额",
            )
        for account, currency, fund, amount in entries:
            current = balances.get((account, fund, currency), Decimal("0"))
            if current - amount < 0:
                raise RuleError(
                    "VOLUNTARY_NEGATIVE",
                    f"买入后 `{fund}` 余额会变成负数",
                    f"先补足 `{account}` 的 `{fund}`，或少买一点",
                )
            _add(balances, account, fund, currency, -amount)
            actual[(account, currency)] -= amount
            allocation_events.append(
                (transaction.date, fund, currency, amount)
            )
        for leg, fund, quantity, cost in zip(security_legs, funds, quantities, costs):
            key = (
                leg.account,
                leg.currency,
                fund,
                leg.cost_currency,
                leg.cost_date or transaction.date,
                leg.cost_number,
            )
            old_quantity, old_cost = holdings.get(key, (Decimal("0"), Decimal("0")))
            holdings[key] = (old_quantity + quantity, old_cost + cost)
        return Decimal("0"), fee_default

    if any(leg.number <= 0 for leg in cash_legs):
        raise RuleError(
            "SECURITIES_AMOUNT_MISMATCH",
            "证券卖出的现金腿必须是流入",
            "检查现金腿方向",
        )
    cash_in = sum((leg.number for leg in cash_legs), Decimal("0"))
    if price is not None:
        proceeds_parts = [price * quantity for quantity in quantities]
        total_proceeds = sum(proceeds_parts, Decimal("0"))
        if cash_in != total_proceeds - fee_total:
            raise RuleError(
                "SECURITIES_AMOUNT_MISMATCH",
                "证券现金流入和成交价-手续费不相等",
                f"现金流入 {cash_in}，成交 {total_proceeds}，手续费 {fee_total}",
            )
        fee_parts = _allocate(fee_total, proceeds_parts)
        net_parts = [
            proceeds - fee_part
            for proceeds, fee_part in zip(proceeds_parts, fee_parts)
        ]
    else:
        total_proceeds = cash_in + fee_total
        proceeds_parts = _allocate(total_proceeds, quantities)
        fee_parts = _allocate(fee_total, quantities)
        net_parts = _allocate(total_proceeds - fee_total, quantities)

    income_total = sum((income.number for income in income_legs), Decimal("0"))
    gain = -income_total
    if abs(gain - (total_proceeds - total_cost)) > Decimal("0.005"):
        raise RuleError(
            "SECURITIES_GAIN_MISMATCH",
            "证券已实现盈亏和成交价-成本不相等",
            f"收益 {gain}，成交 {total_proceeds}，成本 {total_cost}",
        )

    for leg, fund, quantity, cost in zip(security_legs, funds, quantities, costs):
        key = (
            leg.account,
            leg.currency,
            fund,
            leg.cost_currency,
            leg.cost_date or transaction.date,
            leg.cost_number,
        )
        old_quantity, old_cost = holdings.get(key, (Decimal("0"), Decimal("0")))
        if old_quantity < quantity:
            raise RuleError(
                "SECURITIES_LOT_MISSING",
                "卖出的成本批次不存在或数量不足",
                f"检查 {leg.currency} 的成本日期/成本价是否和买入一致",
                details=_security_lot_details(holdings, leg.account, leg.currency),
            )
        new_quantity = old_quantity - quantity
        if new_quantity == 0:
            holdings.pop(key, None)
        else:
            holdings[key] = (new_quantity, old_cost - cost)

    inferred: dict[str, Decimal] = defaultdict(Decimal)
    for fund, amount in zip(funds, net_parts):
        inferred[fund] += amount
    entries = _cash_entries(cash_legs, inferred, cash_default_fund)
    if sum((amount for *_rest, amount in entries), Decimal("0")) != cash_in:
        raise RuleError(
            "SECURITIES_AMOUNT_MISMATCH",
            "现金腿的用途金额合计不等于现金流入",
            "检查现金腿的 fund 切片金额",
        )
    for account, currency, fund, amount in entries:
        _add(balances, account, fund, currency, amount)
        actual[(account, currency)] += amount
        allocation_events.append(
            (transaction.date, fund, currency, -amount)
        )

    for leg, fund, proceeds, cost in zip(
        security_legs, funds, proceeds_parts, costs
    ):
        leg_gain = proceeds - cost
        key = (leg.account, leg.currency, fund, config.currency)
        realized[key] = realized.get(key, Decimal("0")) + leg_gain
    return Decimal("0"), fee_default
