"""按交易形态处理收入、消费、负债、资产转移和换汇。"""

from __future__ import annotations


from collections import defaultdict
from datetime import date
from decimal import Decimal

from .errors import RuleError
from .ledger import Transaction
from .legs import (
    Leg,
    _account_default,
    _add,
    _asset_slices_with_owner,
    _full,
    _infer_full,
    _is_boundary,
    _signed,
    _vector,
)
from .model import FlowEvent, TransferMismatch
from .state import EngineState


def _apply_asset(
    leg: Leg,
    slices: tuple[Slice, ...],
    state: EngineState,
) -> None:
    balances = state.balances
    actual = state.actual
    unbudgeted = state.unbudgeted
    if _is_boundary(slices):
        unbudgeted[(leg.account, leg.currency)] += leg.number
    else:
        for name, amount in zip((item.name for item in slices), _signed(slices, leg.number)):
            _add(balances, leg.account, name, leg.currency, amount)
    actual[(leg.account, leg.currency)] += leg.number


def _apply_income(
    legs: list[Leg],
    transaction: Transaction,
    config,
    state: EngineState,
) -> Decimal:
    day = transaction.date
    source = transaction.source
    balances = state.balances
    actual = state.actual
    unbudgeted = state.unbudgeted
    events = state.events
    assets = [leg for leg in legs if leg.root == "Assets"]
    incomes = [leg for leg in legs if leg.root == "Income"]
    if not assets or len(incomes) != 1:
        raise RuleError(
            "INCOME_SHAPE_UNSUPPORTED",
            "里程碑 3c 只支持至少一资产、一条收入的交易",
            "把复杂收入拆成一笔资产入账和一笔虚拟划拨",
        )
    income = incomes[0]
    if sum((leg.number for leg in legs), Decimal("0")) != 0:
        raise RuleError("NOT_BALANCED", "交易金额合计不为零", "检查金额，保持复式记账平衡")

    for asset in assets:
        asset_slices = _asset_slices_with_owner(asset, config, balances, "income")
        _apply_asset(asset, asset_slices, state)
    income_slices = income.explicit or _full(config.income_category, income.number)
    if not _is_boundary(income_slices):
        for item in income_slices:
            amount = item.amount
            if amount != 0:
                events.append(
                    FlowEvent(day, "income", item.name, income.currency, amount, source)
                )
    if income.explicit is None:
        return -sum(_signed(income_slices, income.number))
    return Decimal("0")


def _apply_expense(
    legs: list[Leg],
    transaction: Transaction,
    config,
    state: EngineState,
) -> Decimal:
    day = transaction.date
    source = transaction.source
    balances = state.balances
    actual = state.actual
    unbudgeted = state.unbudgeted
    expenses = state.expenses
    tracking = state.tracking
    events = state.events
    allocation_events = state.allocation_events
    assets = [leg for leg in legs if leg.root == "Assets"]
    outgoing = [leg for leg in legs if leg.root == "Expenses"]
    if not assets or len(outgoing) != 1:
        raise RuleError(
            "EXPENSE_SHAPE_UNSUPPORTED",
            "里程碑 3c 只支持至少一资产、一条消费的交易",
            "把一笔交易拆成一笔资产支付和一笔消费",
        )
    expense = outgoing[0]
    if sum((leg.number for leg in legs), Decimal("0")) != 0:
        raise RuleError("NOT_BALANCED", "交易金额合计不为零", "检查金额，保持复式记账平衡")

    for asset in assets:
        asset_slices = _asset_slices_with_owner(asset, config, balances, "expense")
        _apply_asset(asset, asset_slices, state)
        for item, amount in zip(asset_slices, _signed(asset_slices, asset.number)):
            if not _is_boundary((item,)):
                allocation_events.append(
                    (day, item.name, asset.currency, -amount)
                )
    expense_slices = expense.explicit or _full(config.expense_category, expense.number)

    if not _is_boundary(expense_slices):
        for item in expense_slices:
            amount = item.amount if expense.number >= 0 else -item.amount
            expenses[(item.name, expense.currency)] += amount
            if amount != 0:
                events.append(
                    FlowEvent(day, "expense", item.name, expense.currency, amount, source)
                )
    for name in expense.tracking:
        tracking[(name, expense.currency)] += expense.number
        if expense.number != 0:
            events.append(
                FlowEvent(day, "tracking", name, expense.currency, expense.number, source)
            )

    if expense.explicit is None:
        return sum(_signed(expense_slices, expense.number))
    return Decimal("0")


def _apply_card_purchase(
    legs: list[Leg],
    transaction: Transaction,
    config,
    state: EngineState,
) -> Decimal:
    """刷卡消费：消费类别计一次，负债科目记责任；资产腿可选。"""

    day = transaction.date
    source = transaction.source
    balances = state.balances
    actual = state.actual
    unbudgeted = state.unbudgeted
    expenses = state.expenses
    tracking = state.tracking
    debts = state.debts
    events = state.events
    allocation_events = state.allocation_events
    assets = [leg for leg in legs if leg.root == "Assets"]
    outgoing = [leg for leg in legs if leg.root == "Expenses"]
    liabilities = [leg for leg in legs if leg.root == "Liabilities"]
    if not outgoing or not liabilities:
        raise RuleError(
            "CARD_SHAPE_UNSUPPORTED",
            "消费和负债交易至少需要消费腿和负债腿",
            "检查这笔交易的分录",
        )
    if sum((leg.number for leg in legs), Decimal("0")) != 0:
        raise RuleError("NOT_BALANCED", "交易金额合计不为零", "检查金额，保持复式记账平衡")

    for asset in assets:
        asset_slices = asset.explicit or _full(
            _account_default(config, asset.account, "expense"), asset.number
        )
        _apply_asset(asset, asset_slices, state)

    default_total = Decimal("0")
    for expense in outgoing:
        expense_slices = expense.explicit or _full(
            config.expense_category, expense.number
        )
        if not _is_boundary(expense_slices):
            for item in expense_slices:
                amount = item.amount if expense.number >= 0 else -item.amount
                expenses[(item.name, expense.currency)] += amount
                if amount != 0:
                    events.append(
                        FlowEvent(day, "expense", item.name, expense.currency, amount, source)
                    )
        for name in expense.tracking:
            tracking[(name, expense.currency)] += expense.number
            if expense.number != 0:
                events.append(
                    FlowEvent(day, "tracking", name, expense.currency, expense.number, source)
                )
        if expense.explicit is None:
            default_total += sum(_signed(expense_slices, expense.number))

    for liability in liabilities:
        if _is_boundary(liability.explicit):
            continue
        liability_slices = liability.explicit or _full(
            config.expense_category, liability.number
        )
        for item, amount in zip(liability_slices, _signed(liability_slices, liability.number)):
            debts[(item.name, liability.currency)] -= amount

    return default_total


def _apply_debt(
    legs: list[Leg],
    transaction: Transaction,
    config,
    state: EngineState,
) -> None:
    """资产和负债之间：还债或借入；允许多个资产/负债腿。"""

    day = transaction.date
    source = transaction.source
    balances = state.balances
    actual = state.actual
    unbudgeted = state.unbudgeted
    debts = state.debts
    debt_totals = state.debt_totals
    events = state.events
    assets = [leg for leg in legs if leg.root == "Assets"]
    liabilities = [leg for leg in legs if leg.root == "Liabilities"]
    if not assets or not liabilities:
        raise RuleError(
            "DEBT_SHAPE_UNSUPPORTED",
            "还款或借入至少需要资产腿和负债腿",
            "检查这笔交易的分录",
        )
    if sum((leg.number for leg in legs), Decimal("0")) != 0:
        raise RuleError("NOT_BALANCED", "交易金额合计不为零", "检查金额，保持复式记账平衡")

    for asset in assets:
        asset_slices = asset.explicit or _full(
            _account_default(config, asset.account, "expense"), asset.number
        )
        _apply_asset(asset, asset_slices, state)

    for liability in liabilities:
        if _is_boundary(liability.explicit):
            continue
        liability_slices = liability.explicit or _full(
            config.expense_category, liability.number
        )
        for item, amount in zip(liability_slices, _signed(liability_slices, liability.number)):
            delta = -amount
            current = debts.get((item.name, liability.currency), Decimal("0"))
            new_balance = current + delta
            if new_balance < 0:
                available = [
                    subject
                    for (subject, currency), value in debts.items()
                    if currency == liability.currency and value > 0
                ]
                if available:
                    hint = "、".join(sorted(available))
                    raise RuleError(
                        "DEBT_OVERPAID",
                        f"还款后 `{item.name}` 责任余额会变成 {new_balance}",
                        f"把这笔还款的 budget 改成原来借款的负债科目（当前有余额：{hint}）",
                    )
                # 没有其他未还负债时，负数负债按“溢缴款/预付”如实记录。
            debts[(item.name, liability.currency)] = new_balance
            if delta > 0:
                debt_totals["borrowed"] += delta
                events.append(
                    FlowEvent(day, "debt_borrowed", item.name, liability.currency, delta, source)
                )
            elif delta < 0:
                debt_totals["repaid"] += -delta
                events.append(
                    FlowEvent(day, "debt_repaid", item.name, liability.currency, -delta, source)
                )


def _apply_income_liability(
    legs: list[Leg],
    config,
    state: EngineState,
) -> Decimal:
    balances = state.balances
    actual = state.actual
    unbudgeted = state.unbudgeted
    debts = state.debts
    """资产 + 收入 + 负债：例如差旅报销里代收代付的部分。"""

    assets = [leg for leg in legs if leg.root == "Assets"]
    incomes = [leg for leg in legs if leg.root == "Income"]
    liabilities = [leg for leg in legs if leg.root == "Liabilities"]
    if not assets or not incomes or not liabilities:
        raise RuleError(
            "INCOME_LIABILITY_SHAPE_UNSUPPORTED",
            "资产 + 收入 + 负债交易缺少必要分录",
            "检查这笔交易的分录",
        )
    if sum((leg.number for leg in legs), Decimal("0")) != 0:
        raise RuleError("NOT_BALANCED", "交易金额合计不为零", "检查金额，保持复式记账平衡")

    default_income = Decimal("0")
    for asset in assets:
        asset_slices = _asset_slices_with_owner(asset, config, balances, "income")
        _apply_asset(asset, asset_slices, state)

    for income in incomes:
        income_slices = income.explicit or _full(config.income_category, income.number)
        if income.explicit is None:
            default_income += -sum(_signed(income_slices, income.number))

    for liability in liabilities:
        if _is_boundary(liability.explicit):
            continue
        liability_slices = liability.explicit or _full(
            config.expense_category, liability.number
        )
        for item, amount in zip(liability_slices, _signed(liability_slices, liability.number)):
            delta = -amount
            current = debts.get((item.name, liability.currency), Decimal("0"))
            new_balance = current + delta
            if new_balance < 0:
                available = [
                    subject
                    for (subject, currency), value in debts.items()
                    if currency == liability.currency and value > 0
                ]
                if available:
                    hint = "、".join(sorted(available))
                    raise RuleError(
                        "DEBT_OVERPAID",
                        f"还款后 `{item.name}` 责任余额会变成 {new_balance}",
                        f"把这笔还款的 budget 改成原来借款的负债科目（当前有余额：{hint}）",
                    )
                # 没有其他未还负债时，负数负债按“溢缴款/预付”如实记录。
            debts[(item.name, liability.currency)] = new_balance

    return default_income


def _apply_transfer(
    legs: list[Leg],
    transaction: Transaction,
    state: EngineState,
    report_currency: str,
) -> None:
    balances = state.balances
    actual = state.actual
    unbudgeted = state.unbudgeted
    mismatches = state.mismatches
    allocation_events = state.allocation_events
    currencies = {leg.currency for leg in legs}
    if len(currencies) > 1:
        _apply_fx_swap(legs, transaction, state, report_currency)
        return
    if sum((leg.number for leg in legs), Decimal("0")) != 0:
        raise RuleError(
            "TRANSFER_NOT_ZERO",
            "资产间转移的金额合计不为零",
            "检查两侧金额，资产搬到资产不应凭空增减",
        )
    accounts = {leg.account for leg in legs}

    if any(_is_boundary(leg.explicit) for leg in legs):
        if len(legs) != 2:
            raise RuleError(
                "BOUNDARY_TRANSFER_UNSUPPORTED",
                "预算外转移暂时只支持一笔转出、一笔转入",
                "把这笔资产转移拆成两笔",
            )
        for leg in legs:
            if _is_boundary(leg.explicit):
                unbudgeted[(leg.account, leg.currency)] += leg.number
            else:
                slices = leg.explicit or _infer_full(
                    leg.account, leg.currency, leg.number, balances
                )
                if leg.number < 0:
                    for item in slices:
                        current = balances.get(
                            (leg.account, item.name, leg.currency), Decimal("0")
                        )
                        if current - item.amount < 0:
                            raise RuleError(
                                "VOLUNTARY_NEGATIVE",
                                f"自愿调减后 `{item.name}` 余额会变成负数",
                                f"从 `{item.name}` 少转一点，或先补足这个用途",
                            )
                for item, amount in zip(slices, _signed(slices, leg.number)):
                    if _is_boundary((item,)):
                        unbudgeted[(leg.account, leg.currency)] += amount
                    else:
                        _add(balances, leg.account, item.name, leg.currency, amount)
            actual[(leg.account, leg.currency)] += leg.number
        return

    if len(accounts) == 1:
        # 同一实际账户下的虚拟调拨：允许两侧用途向量不同。
        deltas: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
        for leg in legs:
            slices = leg.explicit or _infer_full(
                leg.account, leg.currency, leg.number, balances
            )
            for item, amount in zip(slices, _signed(slices, leg.number)):
                deltas[(leg.account, item.name, leg.currency)] += amount
        for key, delta in deltas.items():
            if balances.get(key, Decimal("0")) + delta < 0:
                raise RuleError(
                    "VOLUNTARY_NEGATIVE",
                    f"自愿调减后 `{key[1]}` 余额会变成负数",
                    f"少调一点 `{key[1]}`，或先补足这个用途",
                )
        for key, delta in deltas.items():
            balances[key] += delta
        for leg in legs:
            actual[(leg.account, leg.currency)] += leg.number
        return

    negatives = [leg for leg in legs if leg.number < 0]
    positives = [leg for leg in legs if leg.number > 0]
    if len(negatives) != 1 or len(positives) != 1:
        raise RuleError(
            "TRANSFER_SHAPE_UNSUPPORTED",
            "里程碑 2 只支持一笔转出、一笔转入的跨账户转移",
            "把复杂的资产间转移拆成多笔交易",
        )
    donor, recipient = negatives[0], positives[0]
    if donor.number + recipient.number != 0:
        raise RuleError("TRANSFER_NOT_ZERO", "转出和转入金额不相等", "检查两侧金额")

    donor_slices = donor.explicit or _infer_full(
        donor.account, donor.currency, donor.number, balances
    )
    recipient_slices = recipient.explicit
    if recipient_slices is None:
        recipient_slices = tuple(item for item in donor_slices)
    elif _vector(donor_slices) != _vector(recipient_slices):
        mismatches.append(
            TransferMismatch(
                date=transaction.date,
                from_account=donor.account,
                to_account=recipient.account,
                currency=donor.currency,
                amount=abs(donor.number),
                from_slices=donor_slices,
                to_slices=recipient_slices,
                source=transaction.source,
            )
        )

    for item in donor_slices:
        current = balances.get((donor.account, item.name, donor.currency), Decimal("0"))
        if current - item.amount < 0:
            raise RuleError(
                "VOLUNTARY_NEGATIVE",
                f"自愿调减后 `{item.name}` 余额会变成负数",
                f"从 `{item.name}` 少转一点，或先补足这个用途",
            )
    for item in donor_slices:
        _add(balances, donor.account, item.name, donor.currency, -item.amount)
    for item in recipient_slices:
        _add(balances, recipient.account, item.name, recipient.currency, item.amount)
    actual[(donor.account, donor.currency)] += donor.number
    actual[(recipient.account, recipient.currency)] += recipient.number


def _apply_fx_swap(
    legs: list[Leg],
    transaction: Transaction,
    state: EngineState,
    report_currency: str,
) -> None:
    """同用途的跨币种换汇：不是消费/收入，不产生 allocation G。"""

    balances = state.balances
    actual = state.actual
    allocation_events = state.allocation_events
    if len(legs) != 2:
        raise RuleError(
            "FX_SHAPE_UNSUPPORTED",
            "换汇暂时只支持两腿资产交换",
            "把换汇拆成一笔换入、一笔换出",
        )
    negatives = [leg for leg in legs if leg.number < 0]
    positives = [leg for leg in legs if leg.number > 0]
    if len(negatives) != 1 or len(positives) != 1:
        raise RuleError(
            "FX_SHAPE_UNSUPPORTED",
            "换汇必须一腿换出、一腿换入",
            "检查两腿金额方向",
        )

    subjects: set[str] = set()
    for leg in legs:
        slices = leg.explicit or _infer_full(
            leg.account, leg.currency, leg.number, balances
        )
        if len(slices) != 1:
            raise RuleError(
                "FX_PURPOSE_UNSUPPORTED",
                "换汇暂时只支持单一用途",
                "把两腿都写成一个 fund，或多笔拆开",
            )
        subjects.add(slices[0].name)
    if len(subjects) != 1:
        raise RuleError(
            "FX_PURPOSE_MISMATCH",
            "换汇两腿的用途不一致",
            "两边写成同一个用途；如果确实要改用途，先换汇再显式划拨",
        )
    subject = next(iter(subjects))

    for leg in legs:
        if leg.number < 0:
            current = balances.get((leg.account, subject, leg.currency), Decimal("0"))
            if current + leg.number < 0:
                raise RuleError(
                    "VOLUNTARY_NEGATIVE",
                    f"换汇后 `{subject}` 余额会变成负数",
                    f"先补足 {leg.currency} 的 `{subject}`",
                )
        _add(balances, leg.account, subject, leg.currency, leg.number)
        actual[(leg.account, leg.currency)] += leg.number

    for leg in legs:
        if leg.currency == report_currency:
            allocation_events.append(
                (transaction.date, subject, leg.currency, -leg.number)
            )


def _apply_pad(
    transaction: Transaction,
    config,
    state: EngineState,
) -> tuple[Decimal, Decimal]:
    """首次初始化 pad：等价于给新资产坐标指定默认用途。"""

    balances = state.balances
    actual = state.actual
    assets = [posting for posting in transaction.postings if posting.root == "Assets"]
    equity = [posting for posting in transaction.postings if posting.root == "Equity"]
    if (
        len(transaction.postings) != 2
        or len(assets) != 1
        or len(equity) != 1
        or assets[0].number <= 0
        or equity[0].number >= 0
        or assets[0].number + equity[0].number != 0
        or assets[0].has_cost
        or equity[0].has_cost
        or assets[0].currency != equity[0].currency
    ):
        raise RuleError(
            "PAD_UNSUPPORTED",
            "补差交易形状不支持",
            "只支持首次初始化时一腿正资产、一腿等额 Equity",
        )
    asset = assets[0]
    if (asset.account, asset.currency) in actual:
        raise RuleError(
            "PAD_RECONCILIATION_REVIEW",
            "该资产坐标已有历史，不能再用 pad 初始化",
            "手工改成有用途的真实交易，或核对期初",
        )
    rule = config.accounts.get(asset.account)
    if rule is not None and rule.kind != "balance":
        raise RuleError(
            "PAD_UNSUPPORTED",
            "pad 只能初始化余额账户",
            "检查账户的 kind 配置",
        )
    fund = (rule.fund if rule is not None else None) or config.income_purpose
    _add(balances, asset.account, fund, asset.currency, asset.number)
    actual[(asset.account, asset.currency)] += asset.number
    return Decimal("0"), Decimal("0")
