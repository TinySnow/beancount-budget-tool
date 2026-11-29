"""用官方 Beancount 解析账本，并转换成里程碑 1 需要的只读结构。"""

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
    """一条分录。`number/currency` 是成本或价格折算后的记账金额。"""

    account: str
    root: str
    number: Decimal
    currency: str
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
    path: Path, cutover: date, as_of: date
) -> tuple[tuple[Transaction, ...], tuple[Issue, ...]]:
    """解析账本，返回起算日到截止日之间的交易，以及账本级待审。"""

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
        return (), tuple(issues)

    transactions: list[Transaction] = []
    pre_cutover = []
    for entry in entries:
        if not isinstance(entry, data.Transaction):
            continue
        if entry.date < cutover:
            if any(posting.units.number != 0 for posting in entry.postings):
                pre_cutover.append(entry)
            continue
        if entry.date > as_of:
            continue

        postings = []
        for posting in entry.postings:
            weight = convert.get_weight(posting)
            postings.append(
                Posting(
                    account=posting.account,
                    root=posting.account.split(":")[0],
                    number=weight.number,
                    currency=weight.currency,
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
    if pre_cutover:
        first = pre_cutover[0]
        issues.append(
            Issue(
                code="PRE_CUTOVER_BALANCE",
                at=_source(first.meta),
                problem="里程碑 1 暂不支持非零期初",
                evidence=f"起算日之前有 {len(pre_cutover)} 笔非零交易",
                fix="下一步实现期初拆分；先把起算日调整到期初之后的月初",
                after="期初拆分实现后可继续计算",
            )
        )

    return tuple(transactions), tuple(issues)
