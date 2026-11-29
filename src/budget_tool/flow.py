"""流水账户（flow）的统一处理接口。

外部（engine/report）只认 `handle_flow_transaction` 的返回结果，不关心
当前支持哪几种形状、限制条件是什么。K-1 只支持同用途、等额、两腿的
申购/赎回；以后放宽限制时，只改这个文件内部，外部接口和结果结构不变。
"""

from dataclasses import dataclass
from decimal import Decimal

from .ledger import Transaction
from .model import FlowBookEvent, Issue, Source
from .tags import parse_tag


@dataclass(frozen=True)
class BalanceDelta:
    """余额账户的真实现金变化。"""

    account: str
    subject: str
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class BookDelta:
    """流水账户的累计账面变化；允许为负。"""

    account: str
    subject: str
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class AllocationAdjustment:
    """把流水账户现金流从 allocation G 中抵消，避免内部申赎被当成划拨。"""

    subject: str
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class FlowOutcome:
    """一次流水账户交易的处理结果。"""

    handled: bool
    balance_deltas: tuple[BalanceDelta, ...] = ()
    book_deltas: tuple[BookDelta, ...] = ()
    adjustments: tuple[AllocationAdjustment, ...] = ()
    events: tuple[FlowBookEvent, ...] = ()
    issues: tuple[Issue, ...] = ()


def _issue(
    transaction: Transaction,
    code: str,
    problem: str,
    fix: str,
    after: str = "修好后重新运行",
) -> Issue:
    at = transaction.source
    return Issue(
        code=code,
        at=at,
        problem=problem,
        evidence=f"{at}（{transaction.payee} {transaction.narration}）",
        fix=fix,
        after=after,
    )


def _kind(config, account: str) -> str:
    rule = config.accounts.get(account)
    return rule.kind if rule is not None else "balance"


def _explicit_subject(
    transaction: Transaction,
    raw: object,
    field: str,
    total: Decimal,
) -> tuple[str | None, Issue | None]:
    """解析显式标签；区分“没写”和“写了但不合法”。"""

    if raw is None:
        return None, None
    try:
        slices = parse_tag(raw, field, total)
    except ValueError as exc:
        return None, _issue(
            transaction,
            "FLOW_TAG_INVALID",
            f"{field} 标签不合法：{exc}",
            f'改成单一名目，例如 `{field}: "投资"`',
        )
    if len(slices) != 1 or slices[0].name == "-":
        return None, _issue(
            transaction,
            "FLOW_MULTI_PURPOSE_UNSUPPORTED",
            "流水账户当前只支持单用途",
            "K-1 只支持一个用途；多用途等 K-2",
        )
    return slices[0].name, None


def handle_flow_transaction(
    transaction: Transaction,
    config,
    balances: dict[tuple[str, str, str], Decimal],
) -> FlowOutcome | None:
    """处理含流水账户的交易；没有流水账户时返回 None。"""

    flow_postings = [
        posting
        for posting in transaction.postings
        if posting.root == "Assets" and _kind(config, posting.account) == "flow"
    ]
    if not flow_postings:
        return None

    if not any(posting.number != 0 for posting in transaction.postings):
        return FlowOutcome(handled=True)

    if len(transaction.postings) != 2:
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_SHAPE_UNSUPPORTED",
                    "流水账户当前只支持一笔余额账户 + 一笔流水账户",
                    "把收益、费用或其他分录拆开，等 K-2 支持",
                ),
            ),
        )
    if len(flow_postings) != 1:
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_SHAPE_UNSUPPORTED",
                    "流水账户之间不能直接互转",
                    "先赎回余额账户，再显式申购另一个流水账户",
                ),
            ),
        )

    flow_posting = flow_postings[0]
    other = next(posting for posting in transaction.postings if posting is not flow_posting)
    if other.root != "Assets" or other.has_cost or flow_posting.has_cost:
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_SHAPE_UNSUPPORTED",
                    "流水账户当前只支持无成本、无价格、与余额账户的两腿申赎",
                    "带收益/费用/成本的申赎等 K-2 支持",
                ),
            ),
        )
    if other.currency != flow_posting.currency:
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_CURRENCY_UNSUPPORTED",
                    "流水账户当前只支持报告币种",
                    "先只处理报告币种的申赎",
                ),
            ),
        )
    if abs(other.number) != abs(flow_posting.number):
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_AMOUNT_MISMATCH",
                    "流水账户和余额账户的金额不相等",
                    "K-1 只支持等额申购/赎回；收益和费用等 K-2 支持",
                ),
            ),
        )

    rule = config.accounts.get(flow_posting.account)
    flow_subject, flow_error = _explicit_subject(
        transaction,
        flow_posting.meta.get("fund"),
        "fund",
        abs(flow_posting.number),
    )
    if flow_error is not None:
        return FlowOutcome(handled=True, issues=(flow_error,))
    if flow_subject is None:
        flow_subject = rule.fund if rule is not None else None
    if flow_subject is None:
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_PURPOSE_MISSING",
                    "流水账户没有可用的用途",
                    f"给账户 `{flow_posting.account}` 配一个默认 fund，或在这条分录下显式写 fund",
                ),
            ),
        )

    raw_h = other.meta.get("fund")
    h_subject, h_error = _explicit_subject(
        transaction, raw_h, "fund", abs(other.number)
    )
    if h_error is not None:
        return FlowOutcome(handled=True, issues=(h_error,))
    if h_subject is None:
        account_rule = config.accounts.get(other.account)
        if account_rule is None:
            h_subject = None
        elif other.number < 0:
            h_subject = account_rule.fund or account_rule.debs
        else:
            h_subject = account_rule.fund or account_rule.dibs
    if h_subject is None:
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_BALANCE_PURPOSE_MISSING",
                    "余额账户这一腿没有用途",
                    f"在 `{other.account}` 这一腿补 fund，或给这个账户配默认用途",
                ),
            ),
        )

    if h_subject != flow_subject:
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_PURPOSE_CHANGE_UNSUPPORTED",
                    "申购/赎回同时改变了用途",
                    "K-1 只支持同用途申赎；跨用途等 K-2 按本金计入 G",
                ),
            ),
        )

    if other.number < 0:
        current = balances.get((other.account, h_subject, other.currency), Decimal("0"))
        if current + other.number < 0:
            return FlowOutcome(
                handled=True,
                issues=(
                    _issue(
                        transaction,
                        "VOLUNTARY_NEGATIVE",
                        f"申购后 `{h_subject}` 余额会变成负数",
                        f"从 `{h_subject}` 少买一点，或先补足这个用途",
                    ),
                ),
            )
        kind = "purchase"
    else:
        kind = "redemption"

    amount = abs(flow_posting.number)
    return FlowOutcome(
        handled=True,
        balance_deltas=(
            BalanceDelta(other.account, h_subject, other.currency, other.number),
        ),
        book_deltas=(
            BookDelta(
                flow_posting.account,
                flow_subject,
                flow_posting.currency,
                flow_posting.number,
            ),
        ),
        adjustments=(
            AllocationAdjustment(h_subject, other.currency, -other.number),
        ),
        events=(
            FlowBookEvent(
                date=transaction.date,
                account=flow_posting.account,
                subject=flow_subject,
                currency=flow_posting.currency,
                kind=kind,
                amount=amount,
            ),
        ),
    )
