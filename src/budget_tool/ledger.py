"""用官方 Beancount 解析账本，并转换成里程碑 2 需要的只读结构。"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from beancount import loader
from beancount.core import convert, data

from .errors import InputError
from .model import Issue, Source


@dataclass(frozen=True)
class Posting:
    """一条分录。

    `number/currency` 是原币数量；`weight_number/weight_currency` 是
    成本或价格折算后的记账金额。CNY 普通分录两者相同。
    """

    account: str
    root: str
    number: Decimal
    currency: str
    weight_number: Decimal
    weight_currency: str
    has_cost: bool
    cost_number: Decimal | None
    cost_currency: str | None
    cost_date: date | None
    price_number: Decimal | None
    price_currency: str | None
    source: Source
    meta: dict


@dataclass(frozen=True)
class Transaction:
    """一笔交易。"""

    date: date
    payee: str
    narration: str
    flag: str
    source: Source
    postings: tuple[Posting, ...]
    meta: dict


def _source(meta: dict | None) -> Source:
    meta = meta or {}
    return Source(
        file=str(meta.get("filename", "<未知>")),
        line=int(meta.get("lineno", 0) or 0),
    )


def load_ledger(
    path: Path, cutover: date, as_of: date, currency: str
) -> tuple[
    tuple[Transaction, ...],
    dict[tuple[str, str], Decimal],
    tuple[Issue, ...],
]:
    """解析账本，返回：

    - 起算日到截止日之间的交易；
    - 起算日之前的资产实际余额，用于和 `opening` 对账；
    - 账本级待审。
    """

    path = Path(path)
    if not path.is_file():
        raise InputError("账本文件不存在", str(path))

    entries, errors, _options = loader.load_file(str(path))
    if errors:
        issues = []
        for error in errors:
            issues.append(
                Issue(
                    code="LEDGER_ERROR",
                    at=_source(getattr(error, "source", None)),
                    problem="账本本身有错误",
                    evidence=getattr(error, "message", str(error)),
                    fix="先用 bean-check 或 importer 修好账本，预算工具不修账本",
                    after="账本通过后再运行预算工具",
                )
            )
        return (), {}, tuple(issues)

    opening_actual: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    opening_costed: set[str] = set()
    opening_foreign: set[str] = set()
    opening_liability: set[str] = set()
    transactions: list[Transaction] = []

    for entry in entries:
        if not isinstance(entry, data.Transaction):
            continue
        if entry.date < cutover:
            for posting in entry.postings:
                if posting.account.startswith("Assets:"):
                    if posting.cost is not None:
                        opening_costed.add(posting.account)
                        continue
                    units = posting.units
                    if units.currency != currency:
                        opening_foreign.add(f"{posting.account} {units.currency}")
                    opening_actual[(posting.account, units.currency)] += units.number
                elif posting.account.startswith("Liabilities:") and posting.units.number != 0:
                    opening_liability.add(posting.account)
            continue
        if entry.date > as_of:
            continue

        postings = []
        for posting in entry.postings:
            units = posting.units
            weight = convert.get_weight(posting)
            cost = posting.cost
            price = posting.price
            postings.append(
                Posting(
                    account=posting.account,
                    root=posting.account.split(":")[0],
                    number=units.number,
                    currency=units.currency,
                    weight_number=weight.number,
                    weight_currency=weight.currency,
                    has_cost=cost is not None,
                    cost_number=cost.number if cost is not None else None,
                    cost_currency=cost.currency if cost is not None else None,
                    cost_date=cost.date if cost is not None else None,
                    price_number=price.number if price is not None else None,
                    price_currency=price.currency if price is not None else None,
                    source=_source(posting.meta),
                    meta=dict(posting.meta or {}),
                )
            )
        transactions.append(
            Transaction(
                date=entry.date,
                payee=entry.payee or "",
                narration=entry.narration or "",
                flag=entry.flag or "*",
                source=_source(entry.meta),
                postings=tuple(postings),
                meta=dict(entry.meta or {}),
            )
        )

    issues = []
    if opening_costed:
        issues.append(
            Issue(
                code="OPENING_COST_UNSUPPORTED",
                at=Source(str(Path(path)), 0),
                problem="里程碑 2 暂不支持带成本批次的期初持仓",
                evidence=f"起算日前有 {len(opening_costed)} 个带成本的资产账户",
                fix="把起算日移到这些持仓之后，或等证券期初实现后再跑",
                after="证券期初实现后可继续计算",
            )
        )
    if opening_foreign:
        issues.append(
            Issue(
                code="OPENING_CURRENCY_UNSUPPORTED",
                at=Source(str(Path(path)), 0),
                problem="里程碑 2 暂不支持非报告币种的期初余额",
                evidence="、".join(sorted(opening_foreign)[:5]),
                fix="先把这些账户的期初余额清零，或等外币支持",
                after="外币支持后可继续计算",
            )
        )
    if opening_liability:
        issues.append(
            Issue(
                code="OPENING_LIABILITY_UNSUPPORTED",
                at=Source(str(Path(path)), 0),
                problem="里程碑 2 暂不支持起算日之前的负债余额",
                evidence="、".join(sorted(opening_liability)[:5]),
                fix="把起算日移到负债清零之后，或等负债期初实现",
                after="负债期初实现后可继续计算",
            )
        )

    return tuple(transactions), dict(opening_actual), tuple(issues)
