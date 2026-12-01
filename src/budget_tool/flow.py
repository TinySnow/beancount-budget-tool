"""流水账户（flow）的统一处理接口。

外部（engine/report）只认 `handle_flow_transaction` 的返回结果，不关心
当前支持哪几种形状、限制条件是什么。以后放宽限制时，只改这个文件内部，
外部接口和结果结构不变。
"""

from dataclasses import dataclass
from decimal import Decimal

from .ledger import Transaction
from .model import FlowBookEvent, Issue, Slice, Source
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


def _parse_explicit(
    transaction: Transaction,
    raw: object,
    field: str,
    total: Decimal,
) -> tuple[tuple[Slice, ...] | None, Issue | None]:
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
            f'改成 `{field}: "名称 金额，名称 金额"` 或单一名目',
        )
    if any(item.name == "-" for item in slices):
        return None, _issue(
            transaction,
            "FLOW_BOUNDARY_UNSUPPORTED",
            "流水账户暂不支持预算外边界",
            "先只处理有用途的申赎",
        )
    return slices, None


def _default_slice(name: str | None, total: Decimal) -> tuple[Slice, ...]:
    if name is None:
        return ()
    return (Slice(name, abs(total)),)


def _vector(slices: tuple[Slice, ...]) -> tuple[tuple[str, Decimal], ...]:
    return tuple(sorted((item.name, item.amount) for item in slices))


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

    if len(transaction.postings) not in {2, 3}:
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_SHAPE_UNSUPPORTED",
                    "流水账户当前只支持流水腿 + 余额腿，最多再加一笔收益/费用",
                    "把多余分录拆开",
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
    non_flow = [
        posting for posting in transaction.postings if posting is not flow_posting
    ]
    cash_postings = [
        posting for posting in non_flow if posting.root == "Assets"
    ]
    extra_postings = [
        posting for posting in non_flow if posting.root in {"Income", "Expenses"}
    ]
    if (
        len(cash_postings) != 1
        or len(extra_postings) > 1
        or any(posting.root not in {"Assets", "Income", "Expenses"} for posting in non_flow)
    ):
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_SHAPE_UNSUPPORTED",
                    "流水账户当前只支持流水腿 + 余额腿，最多再加一笔收益/费用",
                    "把多余分录拆开",
                ),
            ),
        )
    other = cash_postings[0]
    extra = extra_postings[0] if extra_postings else None
    if other.has_cost or flow_posting.has_cost or (extra is not None and extra.has_cost):
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_SHAPE_UNSUPPORTED",
                    "流水账户当前只支持无成本、无价格、与余额账户的两腿申赎",
                    "带收益/费用/成本的申赎等以后支持",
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
                    "流水账户当前只支持同一币种",
                    "先只处理同币种的申赎",
                ),
            ),
        )
    if sum((posting.number for posting in transaction.postings), Decimal("0")) != 0:
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_AMOUNT_MISMATCH",
                    "流水账户交易分录合计不为零",
                    "检查流水腿、现金腿和收益/费用腿的金额",
                ),
            ),
        )
    if extra is None and abs(other.number) != abs(flow_posting.number):
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_AMOUNT_MISMATCH",
                    "流水账户和余额账户的金额不相等",
                    "当前只支持等额申购/赎回",
                ),
            ),
        )
    if (other.number > 0) == (flow_posting.number > 0):
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_SHAPE_UNSUPPORTED",
                    "申赎两腿方向相同",
                    "一笔应为余额账户转出/转入，另一笔方向相反",
                ),
            ),
        )

    flow_rule = config.accounts.get(flow_posting.account)
    flow_slices, flow_error = _parse_explicit(
        transaction,
        flow_posting.meta.get("fund"),
        "fund",
        abs(flow_posting.number),
    )
    if flow_error is not None:
        return FlowOutcome(handled=True, issues=(flow_error,))
    if flow_slices is None:
        flow_slices = _default_slice(
            flow_rule.fund if flow_rule is not None else None,
            flow_posting.number,
        )
    if not flow_slices:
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

    h_slices, h_error = _parse_explicit(
        transaction,
        other.meta.get("fund"),
        "fund",
        abs(other.number),
    )
    if h_error is not None:
        return FlowOutcome(handled=True, issues=(h_error,))
    if h_slices is None:
        account_rule = config.accounts.get(other.account)
        default_name = None
        if account_rule is not None:
            if other.number < 0:
                default_name = account_rule.fund or account_rule.debs
            else:
                default_name = account_rule.fund or account_rule.dibs
        h_slices = _default_slice(default_name, other.number)
    if not h_slices:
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

    purchase = flow_posting.number > 0
    kind = "purchase" if purchase else "redemption"
    if extra is not None and (len(h_slices) != 1 or len(flow_slices) != 1):
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_MULTI_PURPOSE_UNSUPPORTED",
                    "带收益/费用的流水申赎暂不支持多用途",
                    "把收益/费用和多用途拆开，或先只处理单一用途",
                ),
            ),
        )
    h_by_name = {item.name: item.amount for item in h_slices}
    balance_deltas: list[BalanceDelta] = []
    book_deltas: list[BookDelta] = []
    adjustments: list[AllocationAdjustment] = []
    events: list[FlowBookEvent] = []

    if _vector(h_slices) == _vector(flow_slices) and extra is None:
        for flow_slice in flow_slices:
            amount = flow_slice.amount
            h_amount = h_by_name[flow_slice.name]
            if h_amount != amount:
                return FlowOutcome(
                    handled=True,
                    issues=(
                        _issue(
                            transaction,
                            "FLOW_AMOUNT_MISMATCH",
                            "同一用途两腿的金额不一致",
                            "检查两侧的 fund 金额",
                        ),
                    ),
                )
            h_signed = -amount if purchase else amount
            if h_signed < 0:
                current = balances.get(
                    (other.account, flow_slice.name, other.currency), Decimal("0")
                )
                if current + h_signed < 0:
                    return FlowOutcome(
                        handled=True,
                        issues=(
                            _issue(
                                transaction,
                                "VOLUNTARY_NEGATIVE",
                                f"申购后 `{flow_slice.name}` 余额会变成负数",
                                f"从 `{flow_slice.name}` 少买一点，或先补足这个用途",
                            ),
                        ),
                    )
            balance_deltas.append(
                BalanceDelta(other.account, flow_slice.name, other.currency, h_signed)
            )
            book_deltas.append(
                BookDelta(
                    flow_posting.account,
                    flow_slice.name,
                    flow_posting.currency,
                    amount if purchase else -amount,
                )
            )
            adjustments.append(
                AllocationAdjustment(flow_slice.name, other.currency, -h_signed)
            )
            events.append(
                FlowBookEvent(
                    date=transaction.date,
                    account=flow_posting.account,
                    subject=flow_slice.name,
                    currency=flow_posting.currency,
                    kind=kind,
                    amount=amount,
                    source=transaction.source,
                    description=f"{transaction.payee} {transaction.narration}".strip(),
                )
            )
    elif extra is not None and h_slices[0].name == flow_slices[0].name:
        flow_slice = flow_slices[0]
        amount = flow_slice.amount
        h_signed = other.number
        current = balances.get(
            (other.account, flow_slice.name, other.currency), Decimal("0")
        )
        if current + h_signed < 0:
            return FlowOutcome(
                handled=True,
                issues=(
                    _issue(
                        transaction,
                        "VOLUNTARY_NEGATIVE",
                        f"申购后 `{flow_slice.name}` 余额会变成负数",
                        f"从 `{flow_slice.name}` 少买一点，或先补足这个用途",
                    ),
                ),
            )
        balance_deltas.append(
            BalanceDelta(other.account, flow_slice.name, other.currency, h_signed)
        )
        book_deltas.append(
            BookDelta(
                flow_posting.account,
                flow_slice.name,
                flow_posting.currency,
                amount if purchase else -amount,
            )
        )
        adjustments.append(
            AllocationAdjustment(
                flow_slice.name, other.currency, -h_signed
            )
        )
        events.append(
            FlowBookEvent(
                date=transaction.date,
                account=flow_posting.account,
                subject=flow_slice.name,
                currency=flow_posting.currency,
                kind=kind,
                amount=amount,
                source=transaction.source,
                description=f"{transaction.payee} {transaction.narration}".strip(),
            )
        )
    elif extra is not None:
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_MULTI_PURPOSE_UNSUPPORTED",
                    "带收益/费用的流水申赎暂不支持改用途",
                    "先按同一用途处理，或拆成多笔",
                ),
            ),
        )
    elif len(h_slices) == 1 and len(flow_slices) == 1:
        h_slice = h_slices[0]
        flow_slice = flow_slices[0]
        h_signed = -flow_slice.amount if purchase else flow_slice.amount
        if h_signed < 0:
            current = balances.get(
                (other.account, h_slice.name, other.currency), Decimal("0")
            )
            if current + h_signed < 0:
                return FlowOutcome(
                    handled=True,
                    issues=(
                        _issue(
                            transaction,
                            "VOLUNTARY_NEGATIVE",
                            f"申购后 `{h_slice.name}` 余额会变成负数",
                            f"从 `{h_slice.name}` 少买一点，或先补足这个用途",
                        ),
                    ),
                )
        balance_deltas.append(
            BalanceDelta(other.account, h_slice.name, other.currency, h_signed)
        )
        book_deltas.append(
            BookDelta(
                flow_posting.account,
                flow_slice.name,
                flow_posting.currency,
                flow_slice.amount if purchase else -flow_slice.amount,
            )
        )
        adjustments.append(
            AllocationAdjustment(
                flow_slice.name,
                flow_posting.currency,
                flow_posting.number,
            )
        )
        events.append(
            FlowBookEvent(
                date=transaction.date,
                account=flow_posting.account,
                subject=flow_slice.name,
                currency=flow_posting.currency,
                kind=kind,
                amount=flow_slice.amount,
                source=transaction.source,
                description=f"{transaction.payee} {transaction.narration}".strip(),
            )
        )
    else:
        return FlowOutcome(
            handled=True,
            issues=(
                _issue(
                    transaction,
                    "FLOW_MULTI_PURPOSE_UNSUPPORTED",
                    "流水账户两侧用途分布不一致",
                    "多用途申赎时两边写成完全相同的用途和金额",
                ),
            ),
        )

    return FlowOutcome(
        handled=True,
        balance_deltas=tuple(balance_deltas),
        book_deltas=tuple(book_deltas),
        adjustments=tuple(adjustments),
        events=tuple(events),
    )
