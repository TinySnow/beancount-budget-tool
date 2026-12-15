"""分录解析、用途切片和资产腿归属规则。"""

from __future__ import annotations


from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .errors import RuleError
from .ledger import Transaction
from .model import Slice, TrackingSlice
from .tags import parse_tag, parse_tracking


@dataclass(frozen=True)
class Leg:
    account: str
    root: str
    number: Decimal
    currency: str
    meta: dict
    explicit: tuple[Slice, ...] | None
    tracking: tuple[TrackingSlice, ...]
    cost_number: Decimal | None = None
    cost_currency: str | None = None
    cost_date: date | None = None
    price_number: Decimal | None = None
    price_currency: str | None = None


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


def parse_legs(transaction: Transaction, currency: str, config) -> list[Leg]:
    legs: list[Leg] = []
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
            tracking = (
                parse_tracking(tracking_raw, abs(posting.number))
                if tracking_raw is not None
                else ()
            )
        except ValueError as exc:
            raise RuleError(
                "TRACKING_INVALID", str(exc), "改成 `tracking: \"专题一 100，专题二 37.2\"`，或只写名字 `tracking: \"专题一，专题二\"`"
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
            Leg(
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


def _asset_slices_with_owner(
    asset: Leg,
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
