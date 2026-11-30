"""里程碑 2 的计算入口：期初、工资、消费、退款、资产互转。"""

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from .chronology import order_same_day
from .config import load_config
from .errors import InputError
from .flow import handle_flow_transaction
from .ledger import Transaction, load_ledger
from .model import (
    AllocationRow,
    Analysis,
    BalanceRow,
    CapInfo,
    DebtRow,
    ExpenseRow,
    FlowBookEvent,
    FlowBookRow,
    FlowEvent,
    TransferMismatch,
    Issue,
    LimitRow,
    SecurityHoldingRow,
    SecurityRealizedRow,
    Slice,
    Source,
    TrackingRow,
    UnbudgetedRow,
)
from .periods import CapPeriod, allocation_targets, cap_at, cycle_at, expense_targets
from .plan import load_plan
from .tags import parse_tag, parse_tracking


class RuleError(Exception):
    """交易本身不满足当前里程碑的规则。"""

    def __init__(
        self,
        code: str,
        problem: str,
        fix: str,
        after: str = "修好后重新运行",
        details: tuple[str, ...] = (),
    ) -> None:
        self.code = code
        self.problem = problem
        self.fix = fix
        self.after = after
        self.details = details
        super().__init__(problem)


@dataclass(frozen=True)
class _Leg:
    account: str
    root: str
    number: Decimal
    currency: str
    meta: dict
    explicit: tuple[Slice, ...] | None
    tracking: tuple[str, ...]
    cost_number: Decimal | None = None
    cost_currency: str | None = None
    cost_date: date | None = None
    price_number: Decimal | None = None
    price_currency: str | None = None


def month_bounds(month: str) -> tuple[date, date, date]:
    """返回自然月起止和统计截止日。"""

    try:
        year_text, month_text = month.split("-", 1)
        year, month_number = int(year_text), int(month_text)
        start = date(year, month_number, 1)
    except (ValueError, TypeError) as exc:
        raise InputError("`--month` 必须是 YYYY-MM") from exc
    if not 1 <= month_number <= 12:
        raise InputError("`--month` 的月份必须在 01 到 12 之间")
    end = date(year, month_number, monthrange(year, month_number)[1])
    today = date.today()
    as_of = end if end <= today else today
    if as_of < start:
        raise InputError("这个月份还没有开始")
    return start, end, as_of


def _add(
    balances: dict[tuple[str, str, str], Decimal],
    account: str,
    subject: str,
    currency: str,
    amount: Decimal,
) -> None:
    balances[(account, subject, currency)] += amount


def _signed(slices: tuple[Slice, ...], number: Decimal) -> tuple[Decimal, ...]:
    sign = Decimal("1") if number >= 0 else Decimal("-1")
    return tuple(item.amount * sign for item in slices)


def _full(subject: str, total: Decimal) -> tuple[Slice, ...]:
    return (Slice(subject, abs(total)),)


def _is_boundary(slices: tuple[Slice, ...] | None) -> bool:
    return slices is not None and len(slices) == 1 and slices[0].name == "-"


def _account_default(config, account: str, kind: str) -> str:
    rule = config.accounts.get(account)
    if rule is not None:
        if rule.fund:
            return rule.fund
        if kind == "income" and rule.dibs:
            return rule.dibs
        if kind == "expense" and rule.debs:
            return rule.debs
    return config.income_purpose if kind == "income" else config.expense_purpose


def _account_kind(config, account: str) -> str:
    rule = config.accounts.get(account)
    return rule.kind if rule is not None else "balance"


def _parse_legs(transaction: Transaction, currency: str, config) -> list[_Leg]:
    legs: list[_Leg] = []
    for posting in transaction.postings:
        if posting.number == 0:
            continue
        if posting.has_cost and _account_kind(config, posting.account) != "securities":
            raise RuleError(
                "SECURITIES_UNSUPPORTED",
                "带成本的分录只能出现在证券账户上",
                "检查账户是否漏配 `kind: securities`",
            )
        if posting.root == "Equity":
            raise RuleError(
                "EQUITY_UNSUPPORTED",
                "里程碑 2 不解释 Equity 分录",
                "把起算日移到初始化交易之后，或等下个里程碑支持",
            )
        if posting.root == "Assets":
            if "budget" in posting.meta:
                raise RuleError(
                    "WRONG_AXIS",
                    "Assets 分录不能写 budget",
                    "把 budget 移到对手方的 Expenses/Income 分录下",
                )
            raw = posting.meta.get("fund")
            field = "fund"
        elif posting.root in {"Income", "Expenses", "Liabilities"}:
            if "fund" in posting.meta:
                raise RuleError(
                    "WRONG_AXIS",
                    f"{posting.root} 分录不能写 fund",
                    "把 fund 移到 Assets 分录下",
                )
            raw = posting.meta.get("budget")
            field = "budget"
        else:
            raise RuleError(
                "ROOT_UNSUPPORTED",
                f"不支持的会计科目根：{posting.root}",
                "检查账户名是否写错",
            )

        tracking_raw = posting.meta.get("tracking")
        if tracking_raw is not None and posting.root != "Expenses":
            raise RuleError(
                "TRACKING_AXIS",
                "tracking 只能写在 Expenses 分录下",
                "把 tracking 移到对应的消费分录下",
            )
        try:
            tracking = parse_tracking(tracking_raw) if tracking_raw is not None else ()
        except ValueError as exc:
            raise RuleError(
                "TRACKING_INVALID", str(exc), "改成 `tracking: \"专题一，专题二\"`"
            ) from exc

        try:
            explicit = parse_tag(raw, field, abs(posting.number)) if raw is not None else None
        except ValueError as exc:
            raise RuleError(
                "TAG_INVALID",
                str(exc),
                f"改成 `{field}: \"名称 金额，名称 金额\"`，或单一名目 `{field}: \"名称\"`",
            ) from exc
        legs.append(
            _Leg(
                account=posting.account,
                root=posting.root,
                number=posting.number,
                currency=posting.currency,
                meta=posting.meta,
                explicit=explicit,
                tracking=tracking,
                cost_number=posting.cost_number,
                cost_currency=posting.cost_currency,
                cost_date=posting.cost_date,
                price_number=posting.price_number,
                price_currency=posting.price_currency,
            )
        )
    if not legs:
        raise RuleError("NO_AMOUNT", "这笔交易没有非零分录", "检查分录金额")
    return legs


def _apply_asset(
    leg: _Leg,
    slices: tuple[Slice, ...],
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
    unbudgeted: dict[tuple[str, str], Decimal],
) -> None:
    if _is_boundary(slices):
        unbudgeted[(leg.account, leg.currency)] += leg.number
    else:
        for name, amount in zip((item.name for item in slices), _signed(slices, leg.number)):
            _add(balances, leg.account, name, leg.currency, amount)
    actual[(leg.account, leg.currency)] += leg.number


def _asset_slices_with_owner(
    asset: _Leg,
    config,
    balances: dict[tuple[str, str, str], Decimal],
    kind: str,
) -> tuple[Slice, ...]:
    """资产腿用途：多用途账户必须显式写 fund，单用途可继承。"""

    if asset.explicit is not None:
        return asset.explicit
    rule = config.accounts.get(asset.account)
    if rule is not None and not rule.payable:
        return _full(_account_default(config, asset.account, kind), asset.number)
    subjects = _nonzero_subjects(balances, asset.account, asset.currency)
    if len(subjects) > 1:
        raise RuleError(
            "FUND_SOURCE_AMBIGUOUS",
            f"多用途账户 `{asset.account}` 的资产腿没有写 fund",
            "在资产腿下补 fund，明确这笔资金归哪个用途",
        )
    return _full(_account_default(config, asset.account, kind), asset.number)


def _apply_income(
    legs: list[_Leg],
    config,
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
    unbudgeted: dict[tuple[str, str], Decimal],
) -> Decimal:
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
        _apply_asset(asset, asset_slices, balances, actual, unbudgeted)
    income_slices = income.explicit or _full(config.income_category, income.number)
    if income.explicit is None:
        return -sum(_signed(income_slices, income.number))
    return Decimal("0")


def _apply_expense(
    legs: list[_Leg],
    day: date,
    config,
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
    unbudgeted: dict[tuple[str, str], Decimal],
    expenses: dict[tuple[str, str], Decimal],
    tracking: dict[tuple[str, str], Decimal],
    events: list[FlowEvent],
    allocation_events: list[tuple[date, str, str, Decimal]],
) -> Decimal:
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
        _apply_asset(asset, asset_slices, balances, actual, unbudgeted)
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
                    FlowEvent(day, "expense", item.name, expense.currency, amount)
                )
    for name in expense.tracking:
        tracking[(name, expense.currency)] += expense.number
        if expense.number != 0:
            events.append(
                FlowEvent(day, "tracking", name, expense.currency, expense.number)
            )

    if expense.explicit is None:
        return sum(_signed(expense_slices, expense.number))
    return Decimal("0")


def _apply_card_purchase(
    legs: list[_Leg],
    day: date,
    config,
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
    unbudgeted: dict[tuple[str, str], Decimal],
    expenses: dict[tuple[str, str], Decimal],
    tracking: dict[tuple[str, str], Decimal],
    debts: dict[tuple[str, str], Decimal],
    events: list[FlowEvent],
    allocation_events: list[tuple[date, str, str, Decimal]],
) -> Decimal:
    """刷卡消费：消费类别计一次，负债科目记责任；资产腿可选。"""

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
        _apply_asset(asset, asset_slices, balances, actual, unbudgeted)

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
                        FlowEvent(day, "expense", item.name, expense.currency, amount)
                    )
        for name in expense.tracking:
            tracking[(name, expense.currency)] += expense.number
            if expense.number != 0:
                events.append(
                    FlowEvent(day, "tracking", name, expense.currency, expense.number)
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
    legs: list[_Leg],
    day: date,
    config,
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
    unbudgeted: dict[tuple[str, str], Decimal],
    debts: dict[tuple[str, str], Decimal],
    debt_totals: dict[str, Decimal],
    events: list[FlowEvent],
) -> None:
    """资产和负债之间：还债或借入；允许多个资产/负债腿。"""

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
        _apply_asset(asset, asset_slices, balances, actual, unbudgeted)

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
                    FlowEvent(day, "debt_borrowed", item.name, liability.currency, delta)
                )
            elif delta < 0:
                debt_totals["repaid"] += -delta
                events.append(
                    FlowEvent(day, "debt_repaid", item.name, liability.currency, -delta)
                )


def _apply_income_liability(
    legs: list[_Leg],
    config,
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
    unbudgeted: dict[tuple[str, str], Decimal],
    debts: dict[tuple[str, str], Decimal],
) -> Decimal:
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
        _apply_asset(asset, asset_slices, balances, actual, unbudgeted)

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


def _nonzero_subjects(
    balances: dict[tuple[str, str, str], Decimal], account: str, currency: str
) -> list[str]:
    return [
        subject
        for (item_account, subject, item_currency), amount in balances.items()
        if item_account == account and item_currency == currency and amount != 0
    ]


def _infer_full(account: str, currency: str, total: Decimal, balances) -> tuple[Slice, ...]:
    subjects = _nonzero_subjects(balances, account, currency)
    if len(subjects) != 1:
        raise RuleError(
            "TRANSFER_INHERIT_AMBIGUOUS",
            "转出分录没有写 fund，转出账户又不是单一用途",
            f"在 {account} 的转出分录下补 fund，或先把这个账户的其他用途转走",
        )
    return (Slice(subjects[0], abs(total)),)


def _vector(slices: tuple[Slice, ...]) -> tuple[tuple[str, Decimal], ...]:
    return tuple(sorted((item.name, item.amount) for item in slices))


def _apply_transfer(
    legs: list[_Leg],
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
    unbudgeted: dict[tuple[str, str], Decimal],
    transaction: Transaction,
    mismatches: list[TransferMismatch],
    allocation_events: list[tuple[date, str, str, Decimal]],
    report_currency: str,
) -> None:
    currencies = {leg.currency for leg in legs}
    if len(currencies) > 1:
        _apply_fx_swap(
            legs,
            balances,
            actual,
            transaction,
            allocation_events,
            report_currency,
        )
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
    legs: list[_Leg],
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
    transaction: Transaction,
    allocation_events: list[tuple[date, str, str, Decimal]],
    report_currency: str,
) -> None:
    """同用途的跨币种换汇：不是消费/收入，不产生 allocation G。"""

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



def _security_fund(config, leg: _Leg) -> str:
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
    security_legs: list[_Leg],
    transaction: Transaction,
    config,
    holdings: dict[tuple[str, str, str, str, date, Decimal], tuple[Decimal, Decimal]],
) -> tuple[Decimal, Decimal]:
    """基金份额拆分：只改数量和单位成本，现金流为零。"""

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
    cash_legs: list[_Leg],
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
    legs: list[_Leg],
    transaction: Transaction,
    config,
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
    expenses: dict[tuple[str, str], Decimal],
    tracking: dict[tuple[str, str], Decimal],
    events: list[FlowEvent],
    allocation_events: list[tuple[date, str, str, Decimal]],
    holdings: dict[tuple[str, str, str, str, date, Decimal], tuple[Decimal, Decimal]],
    realized: dict[tuple[str, str, str, str], Decimal],
) -> tuple[Decimal, Decimal]:
    """证券买入/卖出：按成本记持仓，支持同一笔交易混合资金来源。"""

    security_legs = [leg for leg in legs if _account_kind(config, leg.account) == "securities"]
    cash_legs = [
        leg
        for leg in legs
        if leg.root == "Assets" and _account_kind(config, leg.account) != "securities"
    ]
    fee_legs = [leg for leg in legs if leg.root == "Expenses"]
    income_legs = [leg for leg in legs if leg.root == "Income"]
    if len(security_legs) == 2 and not cash_legs and not fee_legs and not income_legs:
        return _apply_security_split(security_legs, transaction, config, holdings)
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
            events.append(FlowEvent(transaction.date, "expense", item.name, fee.currency, amount))
        for name in fee.tracking:
            tracking[(name, fee.currency)] += fee.number
            events.append(FlowEvent(transaction.date, "tracking", name, fee.currency, fee.number))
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

def _apply_pad(
    transaction: Transaction,
    config,
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
) -> tuple[Decimal, Decimal]:
    """首次初始化 pad：等价于给新资产坐标指定默认用途。"""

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


def _apply(
    transaction: Transaction,
    config,
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
    unbudgeted: dict[tuple[str, str], Decimal],
    expenses: dict[tuple[str, str], Decimal],
    tracking: dict[tuple[str, str], Decimal],
    debts: dict[tuple[str, str], Decimal],
    debt_totals: dict[str, Decimal],
    events: list[FlowEvent],
    mismatches: list[TransferMismatch],
    allocation_events: list[tuple[date, str, str, Decimal]],
    holdings: dict[tuple[str, str, str, str, date, Decimal], tuple[Decimal, Decimal]],
    realized: dict[tuple[str, str, str, str], Decimal],
) -> tuple[Decimal, Decimal]:
    for key in ("fund", "budget", "tracking"):
        if key in transaction.meta:
            raise RuleError(
                "TXN_TAG",
                f"交易级 `{key}` 不允许",
                f"把 `{key}` 移到对应分录下，缩进两格",
            )
    order = transaction.meta.get("budget-order")
    if order is not None:
        if (
            isinstance(order, bool)
            or not isinstance(order, (Decimal, int))
            or (isinstance(order, Decimal) and not order.is_finite())
            or Decimal(order) != Decimal(order).to_integral_value()
        ):
            raise RuleError(
                "BUDGET_ORDER_INVALID",
                "`budget-order` 必须是整数",
                "写成 `budget-order: -1` 这种不加引号的整数；越小越先",
            )
    for posting in transaction.postings:
        if "budget-order" in posting.meta:
            raise RuleError(
                "BUDGET_ORDER_INVALID",
                "`budget-order` 必须写在交易头下面，不能写成分录 metadata",
                "把这一行移到交易头下面、第一条分录前面",
            )
    if not any(posting.number != 0 for posting in transaction.postings):
        # 账本里的 0 元活动赠送等交易是空操作，不参与预算，也不报错。
        return Decimal("0"), Decimal("0")
    if transaction.flag == "P":
        return _apply_pad(transaction, config, balances, actual)

    legs = _parse_legs(transaction, config.currency, config)
    roots = {leg.root for leg in legs}
    if any(_account_kind(config, leg.account) == "securities" for leg in legs):
        return _apply_securities(
            legs,
            transaction,
            config,
            balances,
            actual,
            expenses,
            tracking,
            events,
            allocation_events,
            holdings,
            realized,
        )
    if roots == {"Assets", "Income"}:
        income_default = _apply_income(legs, config, balances, actual, unbudgeted)
        if income_default != 0:
            events.append(
                FlowEvent(
                    transaction.date,
                    "income_default",
                    config.income_category,
                    config.currency,
                    income_default,
                )
            )
        return income_default, Decimal("0")
    if roots == {"Assets", "Expenses"}:
        expense_default = _apply_expense(
            legs,
            transaction.date,
            config,
            balances,
            actual,
            unbudgeted,
            expenses,
            tracking,
            events,
            allocation_events,
        )
        if expense_default != 0:
            events.append(
                FlowEvent(
                    transaction.date,
                    "expense_default",
                    config.expense_category,
                    config.currency,
                    expense_default,
                )
            )
        return Decimal("0"), expense_default
    if roots == {"Assets"}:
        _apply_transfer(
            legs,
            balances,
            actual,
            unbudgeted,
            transaction,
            mismatches,
            allocation_events,
            config.currency,
        )
        return Decimal("0"), Decimal("0")
    if roots in ({"Expenses", "Liabilities"}, {"Assets", "Expenses", "Liabilities"}):
        expense_default = _apply_card_purchase(
            legs,
            transaction.date,
            config,
            balances,
            actual,
            unbudgeted,
            expenses,
            tracking,
            debts,
            events,
            allocation_events,
        )
        if expense_default != 0:
            events.append(
                FlowEvent(
                    transaction.date,
                    "expense_default",
                    config.expense_category,
                    config.currency,
                    expense_default,
                )
            )
        return Decimal("0"), expense_default
    if roots == {"Assets", "Income", "Liabilities"}:
        income_default = _apply_income_liability(
            legs, config, balances, actual, unbudgeted, debts
        )
        if income_default != 0:
            events.append(
                FlowEvent(
                    transaction.date,
                    "income_default",
                    config.income_category,
                    config.currency,
                    income_default,
                )
            )
        return income_default, Decimal("0")
    if roots == {"Assets", "Liabilities"}:
        _apply_debt(
            legs,
            transaction.date,
            config,
            balances,
            actual,
            unbudgeted,
            debts,
            debt_totals,
            events,
        )
        return Decimal("0"), Decimal("0")
    raise RuleError(
        "SHAPE_UNSUPPORTED",
        f"里程碑 2.5 暂不支持这种交易形态：{' + '.join(sorted(roots))}",
        "先处理工资、消费、刷卡、还款、借入和资产间划拨；证券留给后面里程碑",
    )


def _money_text(value: Decimal) -> str:
    return format(value, ".2f")


def _balance_details(
    transaction: Transaction,
    balances: dict[tuple[str, str, str], Decimal],
    holdings: dict[tuple[str, str, str, str, date, Decimal], tuple[Decimal, Decimal]] | None = None,
) -> tuple[str, ...]:
    """失败交易前的账户用途余额，方便判断从哪里调资金。"""

    lines = ["交易前账户余额（不是月末余额）："]
    seen: set[tuple[str, str]] = set()
    deltas: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for posting in transaction.postings:
        if posting.root != "Assets" or posting.number == 0:
            continue
        key = (posting.account, posting.currency)
        deltas[key] += posting.number
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"  {posting.account}  {posting.currency}")
        lines.append(f"    本交易动账：{_money_text(deltas[key])}")
        items = sorted(
            (
                (subject, amount)
                for (account, subject, currency), amount in balances.items()
                if account == posting.account and currency == posting.currency
            ),
            key=lambda item: item[0],
        )
        if not items:
            lines.append("    （无余额）")
        else:
            for subject, amount in items:
                available = amount if amount > 0 else Decimal("0")
                lines.append(
                    f"    {subject}：{_money_text(amount)}"
                    f"（可划出 {_money_text(available)}）"
                )
    if len(lines) == 1:
        return ()
    subjects = {
        subject
        for posting in transaction.postings
        if posting.root == "Assets" and posting.number != 0
        for (account, subject, currency) in balances
        if account == posting.account and currency == posting.currency
    }
    holding_lines: list[str] = []
    holding_total = Decimal("0")
    show_all_holdings = any(
        posting.root == "Assets"
        and posting.number != 0
        and ":证券:" in posting.account
        for posting in transaction.postings
    )
    for (
        account,
        symbol,
        fund,
        currency,
        cost_date,
        cost_number,
    ), (quantity, cost) in sorted((holdings or {}).items()):
        if quantity == 0:
            continue
        if not show_all_holdings and fund not in subjects:
            continue
        holding_lines.append(
            f"  {account} {symbol} {fund} "
            f"{cost_date:%Y-%m-%d} 成本 {_money_text(cost_number)} × "
            f"{_money_text(quantity)} 合计 {_money_text(cost)} {currency}"
        )
        holding_total += cost
    if holding_lines:
        lines.append("交易前证券持仓（按成本）：")
        lines.extend(holding_lines)
        lines.append(f"  证券持仓成本合计：{_money_text(holding_total)}")
        lines.append("  证券要先卖出变成现金，才能用于银行转账；不会自动卖出。")
    lines.append("  以上为该交易前的余额；改用途请明确写虚拟调拨，不会自动挪用其他用途。")
    return tuple(lines)


def _issue(
    transaction: Transaction,
    error: RuleError,
    details: tuple[str, ...] = (),
) -> Issue:
    at = transaction.source
    return Issue(
        code=error.code,
        at=at,
        problem=error.problem,
        evidence=f"{at}（{transaction.payee} {transaction.narration}）",
        fix=error.fix,
        after=error.after,
        details=error.details or details,
    )


def _account_declaration_issues(
    config,
    transactions: tuple[Transaction, ...],
    opening_actual: dict[tuple[str, str], Decimal],
) -> tuple[Issue, ...]:
    """特殊账户族里出现新账户时，要求先在 config 里声明。"""

    def family(account: str) -> str:
        return ":".join(account.split(":")[:3])

    special_families = {
        family(account)
        for account, rule in config.accounts.items()
        if rule.kind in {"flow", "securities"} or not rule.payable
    }
    seen: dict[str, Source] = {}
    for transaction in transactions:
        for posting in transaction.postings:
            if posting.root != "Assets" or posting.account in config.accounts:
                continue
            if family(posting.account) in special_families:
                seen.setdefault(posting.account, transaction.source)
    for account, _currency in opening_actual:
        if account not in config.accounts and family(account) in special_families:
            seen.setdefault(account, Source(str(config.path), 0))
    issues: list[Issue] = []
    for account, source in sorted(seen.items()):
        issues.append(
            Issue(
                code="ACCOUNT_DECLARATION_MISSING",
                at=source,
                problem=f"账户 `{account}` 未在 ledger.accounts 中声明",
                evidence=f"同组账户已有 flow/securities/不可支付声明：{family(account)}",
                fix=(
                    f"在 `ledger.accounts.{account}` 下补 `kind`、默认 `fund` 或 `payable`"
                ),
                after="声明后重新运行",
            )
        )
    return tuple(issues)


def _opening_issues(
    config, opening_actual: dict[tuple[str, str], Decimal]
) -> tuple[Issue, ...]:
    issues: list[Issue] = []
    at = Source(str(config.path), 0)
    actual = {key: value for key, value in opening_actual.items() if value != 0}

    for (account, currency), actual_amount in actual.items():
        declared = sum(
            amount
            for (item_account, item_currency, _subject), amount in config.opening.items()
            if item_account == account and item_currency == currency
        )
        if declared == 0:
            issues.append(
                Issue(
                    code="OPENING_MISSING",
                    at=at,
                    problem="这个账户有期初余额，但没有在 opening 里拆分用途",
                    evidence=f"{account} {currency} 起算日余额 {actual_amount}",
                    fix=f"在 config.yml 的 opening 下补 `{account}` 的 `{currency}` 用途拆分，合计等于 {actual_amount}",
                    after="补齐后这条会消失",
                )
            )
        elif declared != actual_amount:
            issues.append(
                Issue(
                    code="OPENING_MISMATCH",
                    at=at,
                    problem="opening 的用途合计和账户真实余额不一致",
                    evidence=f"{account} {currency} 真实余额 {actual_amount}，opening 合计 {declared}，差 {declared - actual_amount}",
                    fix=f"调整 `{account}` 的 `{currency}` 用途金额，使合计等于 {actual_amount}",
                    after="补齐后这条会消失",
                )
            )

    for (account, currency, subject), amount in config.opening.items():
        if (account, currency) not in actual and amount != 0:
            issues.append(
                Issue(
                    code="OPENING_EXTRA",
                    at=at,
                    problem="opening 里的账户或币种在起算日没有对应余额",
                    evidence=f"{account} {currency} {subject} 写了 {amount}",
                    fix=f"删掉 `{account}` 的 `{currency}` 这一项，或核对账户名/币种",
                    after="删除后这条会消失",
                )
            )
    return tuple(issues)


def _debs_cash(
    balances: dict[tuple[str, str, str], Decimal], config
) -> Decimal:
    """默认支出用途在可支付账户里的现金。"""

    totals: dict[str, Decimal] = defaultdict(Decimal)
    for (account, subject, currency), amount in balances.items():
        if currency != config.currency:
            continue
        rule = config.accounts.get(account)
        if rule is not None and not rule.payable:
            continue
        totals[subject] += amount
    total = totals.get(config.expense_purpose, Decimal("0"))
    protected_shortfall = sum(
        (amount for subject, amount in totals.items() if subject != config.expense_purpose and amount < 0),
        Decimal("0"),
    )
    return total + protected_shortfall


def _category_spent(
    events: list[FlowEvent],
    subject: str,
    currency: str,
    start: date,
    as_of: date,
) -> Decimal:
    """某类别（含子类）在一个窗口内的净消费。"""

    return sum(
        (
            event.amount
            for event in events
            if event.kind == "expense"
            and event.currency == currency
            and start <= event.date <= as_of
            and (event.subject == subject or event.subject.startswith(subject + "."))
        ),
        Decimal("0"),
    )


def _limit_rows(
    plan,
    cap: CapPeriod,
    as_of: date,
    events: list[FlowEvent],
    config,
    balances: dict[tuple[str, str, str], Decimal],
    debs_now: Decimal,
    debs_start: Decimal,
) -> tuple[tuple[LimitRow, ...], tuple[Issue, ...]]:
    """按当前周期生成限额五列；null 目标和用途目标先待审。"""

    targets = expense_targets(plan, cap.start)
    fund_subjects = {subject for (_account, subject, _currency) in balances}
    categories = {event.subject for event in events if event.kind == "expense"}
    rows: list[LimitRow] = []
    issues: list[Issue] = []
    at = Source(str(config.path), 0)

    for subject, target in sorted(targets.items()):
        if target.kind == "null":
            issues.append(
                Issue(
                    code="TARGET_NULL",
                    at=at,
                    problem="这个限额目标写了 null，还没决定",
                    evidence=f"`expense_targets.{subject}` 是 null",
                    fix=f"把 `{subject}` 改成金额，或改成 `not_assessed`",
                    after="确定后即可计算最多可花",
                )
            )
            continue
        is_category = subject in categories or any(
            name.startswith(subject + ".") for name in categories
        )
        if subject in fund_subjects and not is_category:
            issues.append(
                Issue(
                    code="TARGET_PURPOSE_UNSUPPORTED",
                    at=at,
                    problem="当前小步只支持给消费类别设限额，还不支持给用途设限额",
                    evidence=f"`expense_targets.{subject}` 指向的是用途",
                    fix=f"先给对应的消费类别设上限，或等用途限额这一小步",
                    after="用途限额实现后可计算",
                )
            )
            continue

        spent = _category_spent(events, subject, config.currency, cap.start, as_of)
        carryover = debs_start
        if target.kind == "not_assessed":
            rows.append(
                LimitRow(
                    subject=subject,
                    currency=config.currency,
                    plan=None,
                    spent=spent,
                    theoretical=None,
                    actual=debs_now,
                    max_spendable=None,
                    carryover=carryover,
                    overspend=Decimal("0"),
                    cash_shortfall=Decimal("0"),
                    status="不考核",
                )
            )
            continue

        plan_amount = target.amount or Decimal("0")
        theoretical = plan_amount - spent
        max_spendable = min(theoretical, debs_now)
        overspend = max(Decimal("0"), -theoretical)
        cash_shortfall = max(Decimal("0"), -debs_now)
        if overspend > 0:
            status = "超支"
        elif cash_shortfall > 0:
            status = "现金缺口"
        else:
            status = "正常"
        rows.append(
            LimitRow(
                subject=subject,
                currency=config.currency,
                plan=plan_amount,
                spent=spent,
                theoretical=theoretical,
                actual=debs_now,
                max_spendable=max_spendable,
                carryover=carryover,
                overspend=overspend,
                cash_shortfall=cash_shortfall,
                status=status,
            )
        )
    return tuple(rows), tuple(issues)


def _subject_totals(
    balances: dict[tuple[str, str, str], Decimal], currency: str
) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for (_account, subject, item_currency), amount in balances.items():
        if item_currency == currency:
            totals[subject] += amount
    return dict(totals)


def _allocation_rows(
    plan,
    month_start: date,
    month_label: str,
    start_balances: dict[tuple[str, str, str], Decimal],
    end_balances: dict[tuple[str, str, str], Decimal],
    config,
    adjustments: dict[tuple[str, str], Decimal] | None = None,
) -> tuple[tuple[AllocationRow, ...], tuple[Issue, ...]]:
    """按自然月给出增值目标的计划、实际、差额和期末余额。"""

    targets = allocation_targets(plan, month_start.year, month_start.month)
    start_totals = _subject_totals(start_balances, config.currency)
    end_totals = _subject_totals(end_balances, config.currency)
    declared = set(plan.purposes)
    rows: list[AllocationRow] = []
    issues: list[Issue] = []
    at = Source(str(config.path), 0)

    for subject, target in sorted(targets.items()):
        if target.kind == "null":
            issues.append(
                Issue(
                    code="ALLOCATION_TARGET_NULL",
                    at=at,
                    problem="这个增值目标写了 null，还没决定",
                    evidence=f"`allocation_targets.{subject}` 是 null",
                    fix=f"把 `{subject}` 改成金额，或改成 `not_assessed`",
                    after="确定后即可计算差额",
                )
            )
            continue
        actual = end_totals.get(subject, Decimal("0")) - start_totals.get(
            subject, Decimal("0")
        )
        if adjustments is not None:
            actual += adjustments.get((subject, config.currency), Decimal("0"))
        balance = end_totals.get(subject, Decimal("0"))
        if target.kind == "not_assessed":
            rows.append(
                AllocationRow(
                    subject=subject,
                    currency=config.currency,
                    plan=None,
                    actual=actual,
                    difference=None,
                    balance=balance,
                    status="不考核",
                    month=month_label,
                )
            )
            continue
        plan_amount = target.amount or Decimal("0")
        difference = actual - plan_amount
        status = "达标" if difference >= 0 else "未达标"
        if (
            subject not in start_totals
            and subject not in end_totals
            and subject not in declared
        ):
            status = "科目未出现"
        rows.append(
            AllocationRow(
                subject=subject,
                currency=config.currency,
                plan=plan_amount,
                actual=actual,
                difference=difference,
                balance=balance,
                status=status,
                month=month_label,
            )
        )
    return tuple(rows), tuple(issues)


def _pending(
    config,
    plan,
    start: date,
    end: date,
    as_of: date,
    issues: tuple[Issue, ...],
    mode: str = "month",
) -> Analysis:
    return Analysis(
        status="pending",
        config=config,
        plan=plan,
        period_start=start,
        period_end=end,
        as_of=as_of,
        balances=(),
        expenses=(),
        tracking=(),
        debts=(),
        unbudgeted=(),
        events=(),
        flow_books=(),
        flow_events=(),
        transfer_mismatches=(),
        securities=(),
        securities_realized=(),
        cap=None,
        limits=(),
        allocations=(),
        income_default=Decimal("0"),
        expense_default=Decimal("0"),
        debt_borrowed=Decimal("0"),
        debt_repaid=Decimal("0"),
        issues=issues,
        mode=mode,
    )


def _next_month_start(day: date) -> date:
    if day.month == 12:
        return date(day.year + 1, 1, 1)
    return date(day.year, day.month + 1, 1)


def compute(
    config_path: Path,
    month: str | None = None,
    cycle_start: str | None = None,
    *,
    collect_all: bool = False,
) -> Analysis:
    """读入三份输入，算出月报或发薪周期报告。

    `collect_all=True` 用于待审巡检：跳过出问题的交易继续扫，尽量列出全部
    待审项；此时数字不可信，只用于补标签。
    """

    config = load_config(Path(config_path))
    plan = load_plan(config.budgets)

    if cycle_start is not None:
        try:
            start = date.fromisoformat(cycle_start)
        except ValueError as exc:
            raise InputError("`--cycle` 必须是 YYYY-MM-DD") from exc
        cap = cycle_at(plan, start)
        if cap is None:
            raise InputError("budget.yml 里没有这个周期起点", str(config.budgets))
        end = cap.end
        today = date.today()
        as_of = end if end is not None and end <= today else today
        if as_of < start:
            raise InputError("这个周期还没有开始")
        mode = "salary"
        period_end = end if end is not None else as_of
    else:
        if month is None:
            raise InputError("请提供 --month 或 --cycle")
        start, end, as_of = month_bounds(month)
        mode = "month"
        cap = cap_at(plan, as_of)
        period_end = end

    transactions, opening_actual, ledger_issues = load_ledger(
        config.ledger, config.cutover, as_of, config.currency
    )
    transactions = order_same_day(transactions)
    if ledger_issues:
        return _pending(config, plan, start, period_end, as_of, ledger_issues, mode)

    declaration_issues = _account_declaration_issues(
        config, transactions, opening_actual
    )
    if declaration_issues:
        return _pending(
            config, plan, start, period_end, as_of, declaration_issues, mode
        )

    opening_issues = _opening_issues(config, opening_actual)
    if opening_issues:
        return _pending(config, plan, start, period_end, as_of, opening_issues, mode)

    balances: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    for (account, currency, subject), amount in config.opening.items():
        _add(balances, account, subject, currency, amount)

    actual: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for (account, currency), amount in opening_actual.items():
        actual[(account, currency)] += amount

    # 报告期内按自然月切窗口；工资周期可能跨月。
    month_windows: list[tuple[date, date, date]] = []
    if mode == "salary":
        cursor = date(start.year, start.month, 1)
        while cursor <= as_of:
            month_end = date(cursor.year, cursor.month, monthrange(cursor.year, cursor.month)[1])
            window_start = max(cursor, start)
            window_end = min(month_end, as_of)
            month_windows.append((cursor, window_start, window_end))
            cursor = _next_month_start(cursor)
    else:
        month_windows = [(start, start, as_of)]

    boundaries: set[date] = {window_start for _month, window_start, _end in month_windows}
    for _month, _window_start, window_end in month_windows:
        if window_end < as_of:
            boundaries.add(_next_month_start(window_end))
    pending_boundaries = sorted(boundaries)
    snapshots: dict[date, dict[tuple[str, str, str], Decimal]] = {}
    while pending_boundaries and pending_boundaries[0] <= config.cutover:
        boundary = pending_boundaries.pop(0)
        snapshots[boundary] = dict(balances)

    unbudgeted: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    book: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    allocation_events: list[tuple[date, str, str, Decimal]] = []
    flow_events: list[FlowBookEvent] = []
    mismatches: list[TransferMismatch] = []
    holdings: dict[
        tuple[str, str, str, str, date, Decimal], tuple[Decimal, Decimal]
    ] = {}
    realized: dict[tuple[str, str, str, str], Decimal] = {}
    expenses: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    tracking: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    debts: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    debt_totals = {"borrowed": Decimal("0"), "repaid": Decimal("0")}
    events: list[FlowEvent] = []
    issues: list[Issue] = []

    cap_start_debs: Decimal | None = None
    if cap is not None and cap.start <= config.cutover:
        cap_start_debs = _debs_cash(balances, config)

    for transaction in transactions:
        while pending_boundaries and pending_boundaries[0] <= transaction.date:
            boundary = pending_boundaries.pop(0)
            snapshots[boundary] = dict(balances)
        if cap is not None and cap_start_debs is None and transaction.date >= cap.start:
            cap_start_debs = _debs_cash(balances, config)
        flow = handle_flow_transaction(transaction, config, balances)
        if flow is not None:
            if flow.issues:
                details = _balance_details(transaction, balances, holdings)
                issues.extend(
                    Issue(
                        code=issue.code,
                        at=issue.at,
                        problem=issue.problem,
                        evidence=issue.evidence,
                        fix=issue.fix,
                        after=issue.after,
                        details=issue.details or details,
                    )
                    for issue in flow.issues
                )
                if not collect_all:
                    break
                continue
            for delta in flow.balance_deltas:
                _add(balances, delta.account, delta.subject, delta.currency, delta.amount)
                actual[(delta.account, delta.currency)] += delta.amount
            for delta in flow.book_deltas:
                book[(delta.account, delta.subject, delta.currency)] += delta.amount
            for adjustment in flow.adjustments:
                allocation_events.append(
                    (transaction.date, adjustment.subject, adjustment.currency, adjustment.amount)
                )
            flow_events.extend(flow.events)
            continue
        try:
            _apply(
                transaction,
                config,
                balances,
                actual,
                unbudgeted,
                expenses,
                tracking,
                debts,
                debt_totals,
                events,
                mismatches,
                allocation_events,
                holdings,
                realized,
            )
        except RuleError as error:
            issues.append(
                _issue(
                    transaction,
                    error,
                    _balance_details(transaction, balances, holdings),
                )
            )
            if not collect_all:
                break

    for boundary in pending_boundaries:
        snapshots[boundary] = dict(balances)
    if cap is not None and cap_start_debs is None:
        cap_start_debs = _debs_cash(balances, config)

    if issues:
        return _pending(config, plan, start, period_end, as_of, tuple(issues), mode)

    for (account, currency), actual_amount in actual.items():
        subject_total = sum(
            amount
            for (item_account, _subject, item_currency), amount in balances.items()
            if item_account == account and item_currency == currency
        )
        subject_total += unbudgeted.get((account, currency), Decimal("0"))
        if subject_total != actual_amount:
            raise RuntimeError(
                f"内部对账失败：{account} {currency} 账户余额 {actual_amount}，用途合计 {subject_total}"
            )

    allocations: list[AllocationRow] = []
    for month_start, window_start, window_end in month_windows:
        start_balances = snapshots.get(window_start)
        if start_balances is None:
            raise RuntimeError(f"内部错误：缺少 {window_start} 的余额快照")
        if window_end == as_of:
            end_balances = balances
        else:
            end_balances = snapshots.get(_next_month_start(window_end))
            if end_balances is None:
                raise RuntimeError(f"内部错误：缺少 {window_end} 的期末余额快照")
        adjustments: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
        for day, subject, currency, amount in allocation_events:
            if window_start <= day <= window_end:
                adjustments[(subject, currency)] += amount
        rows, allocation_issues = _allocation_rows(
            plan,
            month_start,
            f"{month_start:%Y-%m}",
            start_balances,
            end_balances,
            config,
            adjustments,
        )
        if allocation_issues:
            return _pending(config, plan, start, period_end, as_of, allocation_issues, mode)
        allocations.extend(rows)

    rows = tuple(
        BalanceRow(account=account, subject=subject, currency=currency, amount=amount)
        for (account, subject, currency), amount in sorted(balances.items())
        if amount != 0
    )
    debt_rows = tuple(
        DebtRow(subject=subject, currency=currency, amount=amount)
        for (subject, currency), amount in sorted(debts.items())
        if amount != 0
    )
    unbudgeted_rows = tuple(
        UnbudgetedRow(account=account, currency=currency, amount=amount)
        for (account, currency), amount in sorted(unbudgeted.items())
        if amount != 0
    )

    month_expenses: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    month_tracking: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    month_income_default = Decimal("0")
    month_expense_default = Decimal("0")
    month_borrowed = Decimal("0")
    month_repaid = Decimal("0")
    for event in events:
        if not (start <= event.date <= as_of):
            continue
        if event.kind == "expense":
            month_expenses[(event.subject, event.currency)] += event.amount
        elif event.kind == "tracking":
            month_tracking[(event.subject, event.currency)] += event.amount
        elif event.kind == "income_default":
            if event.currency == config.currency:
                month_income_default += event.amount
        elif event.kind == "expense_default":
            if event.currency == config.currency:
                month_expense_default += event.amount
        elif event.kind == "debt_borrowed":
            if event.currency == config.currency:
                month_borrowed += event.amount
        elif event.kind == "debt_repaid":
            if event.currency == config.currency:
                month_repaid += event.amount

    expense_rows = tuple(
        ExpenseRow(subject=subject, currency=currency, amount=amount)
        for (subject, currency), amount in sorted(month_expenses.items())
        if amount != 0
    )
    tracking_rows = tuple(
        TrackingRow(name=name, currency=currency, amount=amount)
        for (name, currency), amount in sorted(month_tracking.items())
        if amount != 0
    )

    flow_book_rows = tuple(
        FlowBookRow(account=account, subject=subject, currency=currency, amount=amount)
        for (account, subject, currency), amount in sorted(book.items())
        if amount != 0
    )
    period_flow_events = tuple(
        event for event in flow_events if start <= event.date <= as_of
    )

    aggregated: dict[tuple[str, str, str, str], list[Decimal]] = {}
    for (account, symbol, fund, cost_currency, _cost_date, _cost_number), (
        quantity,
        cost,
    ) in holdings.items():
        key = (account, symbol, fund, cost_currency)
        values = aggregated.setdefault(key, [Decimal("0"), Decimal("0")])
        values[0] += quantity
        values[1] += cost
    security_rows = tuple(
        SecurityHoldingRow(
            account=account,
            symbol=symbol,
            fund=fund,
            currency=cost_currency,
            quantity=quantity,
            cost=cost,
            cost_unit=cost / quantity if quantity != 0 else Decimal("0"),
        )
        for (account, symbol, fund, cost_currency), (quantity, cost) in sorted(
            aggregated.items()
        )
    )

    realized_rows = tuple(
        SecurityRealizedRow(
            account=account,
            symbol=symbol,
            fund=fund,
            currency=currency,
            amount=amount,
        )
        for (account, symbol, fund, currency), amount in sorted(realized.items())
    )

    limits: tuple[LimitRow, ...] = ()
    cap_info: CapInfo | None = None
    if cap is not None:
        debs_now = _debs_cash(balances, config)
        debs_start = cap_start_debs if cap_start_debs is not None else debs_now
        limits, limit_issues = _limit_rows(
            plan,
            cap,
            as_of,
            events,
            config,
            balances,
            debs_now,
            debs_start,
        )
        if limit_issues:
            return _pending(config, plan, start, period_end, as_of, limit_issues, mode)
        cap_info = CapInfo(start=cap.start, end=cap.end)

    return Analysis(
        status="certified",
        config=config,
        plan=plan,
        period_start=start,
        period_end=period_end,
        as_of=as_of,
        balances=rows,
        expenses=expense_rows,
        tracking=tracking_rows,
        debts=debt_rows,
        unbudgeted=unbudgeted_rows,
        events=tuple(events),
        flow_books=flow_book_rows,
        flow_events=period_flow_events,
        transfer_mismatches=tuple(mismatches),
        securities=security_rows,
        securities_realized=realized_rows,
        cap=cap_info,
        limits=limits,
        allocations=tuple(allocations),
        income_default=month_income_default,
        expense_default=month_expense_default,
        debt_borrowed=month_borrowed,
        debt_repaid=month_repaid,
        issues=(),
        mode=mode,
    )
