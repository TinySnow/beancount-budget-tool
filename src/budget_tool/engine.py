"""里程碑 1 的计算入口：把三份输入变成用途余额。

这一版只支持例 1 的交易形态：
- 一笔 Assets + Income；
- 一笔 Assets 之间的虚拟划拨。

其他形态明确待审，不猜。
"""

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from .config import load_config
from .errors import InputError
from .ledger import Transaction, load_ledger
from .model import Analysis, BalanceRow, Issue
from .plan import load_plan
from .tags import parse_subject


class RuleError(Exception):
    """交易本身不满足里程碑 1 的规则。"""

    def __init__(self, code: str, problem: str, fix: str, after: str = "修好后重新运行") -> None:
        self.code = code
        self.problem = problem
        self.fix = fix
        self.after = after
        super().__init__(problem)


@dataclass(frozen=True)
class _Leg:
    account: str
    root: str
    number: Decimal
    currency: str
    meta: dict
    explicit: str | None


def month_bounds(month: str) -> tuple[date, date, date]:
    """返回自然月起止和统计截止日。

    历史月份截止到月末；当前月份截止到今天；未来月份直接报错。
    """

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
    key = (account, subject, currency)
    balances[key] += amount


def _rule_subject(config, account: str, fallback: str) -> str:
    rule = config.accounts.get(account)
    if rule is not None:
        if rule.fund:
            return rule.fund
        if rule.dibs:
            return rule.dibs
    return fallback


def _parse_legs(transaction: Transaction, currency: str) -> list[_Leg]:
    legs: list[_Leg] = []
    for posting in transaction.postings:
        if posting.number == 0:
            continue
        if posting.currency != currency:
            raise RuleError(
                "FOREIGN_UNSUPPORTED",
                "里程碑 1 暂不支持非报告币种",
                f"这笔分录是 {posting.currency}，先改成 {currency} 或等外币支持",
            )
        if posting.root == "Equity":
            raise RuleError(
                "EQUITY_UNSUPPORTED",
                "里程碑 1 不解释 Equity 分录",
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
        if "tracking" in posting.meta:
            raise RuleError(
                "TRACKING_UNSUPPORTED",
                "里程碑 1 暂不支持 tracking",
                "先去掉 tracking，等专题统计实现后再加",
            )
        try:
            explicit = parse_subject(raw, field) if raw is not None else None
        except ValueError as exc:
            raise RuleError("TAG_INVALID", str(exc), "改成单一名目，例如 fund: \"自由资金\"") from exc
        legs.append(
            _Leg(
                account=posting.account,
                root=posting.root,
                number=posting.number,
                currency=posting.currency,
                meta=posting.meta,
                explicit=explicit,
            )
        )
    if not legs:
        raise RuleError("NO_AMOUNT", "这笔交易没有非零分录", "检查分录金额")
    return legs


def _apply_income(
    legs: list[_Leg],
    config,
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
) -> Decimal:
    assets = [leg for leg in legs if leg.root == "Assets"]
    incomes = [leg for leg in legs if leg.root == "Income"]
    if len(assets) != 1 or len(incomes) != 1:
        raise RuleError(
            "INCOME_SHAPE_UNSUPPORTED",
            "里程碑 1 只支持一资产一收入的交易",
            "把工资交易拆成一笔资产入账和一笔虚拟划拨",
        )
    asset, income = assets[0], incomes[0]
    if asset.explicit == "-" or income.explicit == "-":
        raise RuleError(
            "BOUNDARY_UNSUPPORTED",
            "里程碑 1 暂不支持 `-` 预算外分录",
            "先去掉 `-`，或等下个里程碑支持",
        )
    if asset.number + income.number != 0:
        raise RuleError(
            "NOT_BALANCED",
            "资产腿和收入腿金额不相等",
            "检查金额，保持复式记账平衡",
        )

    subject = asset.explicit or _rule_subject(config, asset.account, config.income_purpose)
    _add(balances, asset.account, subject, asset.currency, asset.number)
    actual[(asset.account, asset.currency)] += asset.number

    default_income = Decimal("0")
    if income.explicit is None:
        default_income = -income.number
    return default_income


def _apply_transfer(
    legs: list[_Leg],
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
) -> None:
    if any(leg.explicit == "-" for leg in legs):
        raise RuleError(
            "BOUNDARY_UNSUPPORTED",
            "里程碑 1 暂不支持 `-` 预算外分录",
            "先去掉 `-`，或等下个里程碑支持",
        )
    total = sum((leg.number for leg in legs), Decimal("0"))
    if total != 0:
        raise RuleError(
            "TRANSFER_NOT_ZERO",
            "资产间转移的金额合计不为零",
            "检查两侧金额，资产搬到资产不应凭空增减",
        )

    negatives = [leg for leg in legs if leg.number < 0]
    if len(negatives) != 1:
        raise RuleError(
            "TRANSFER_SHAPE_UNSUPPORTED",
            "里程碑 1 只支持一笔转出、一笔或几笔转入",
            "把复杂的资产间转移拆成多笔交易",
        )
    donor = negatives[0]

    if donor.explicit is not None:
        base_subject = donor.explicit
    else:
        candidates = [
            subject
            for (account, subject, currency), amount in balances.items()
            if account == donor.account and currency == donor.currency and amount != 0
        ]
        if len(candidates) != 1:
            raise RuleError(
                "TRANSFER_INHERIT_AMBIGUOUS",
                "转出分录没有写 fund，转出账户又不是单一用途",
                f"在 {donor.account} 的转出分录下补 fund，或先把这个账户的其他用途转走",
            )
        base_subject = candidates[0]

    donor_after = balances.get((donor.account, base_subject, donor.currency), Decimal("0")) + donor.number
    if donor_after < 0:
        raise RuleError(
            "VOLUNTARY_NEGATIVE",
            f"自愿调减后 `{base_subject}` 余额会变成 {donor_after}",
            f"从 `{base_subject}` 少转一点，或先补足这个用途",
        )

    for leg in legs:
        subject = leg.explicit or base_subject
        _add(balances, leg.account, subject, leg.currency, leg.number)
        actual[(leg.account, leg.currency)] += leg.number


def _apply(
    transaction: Transaction,
    config,
    balances: dict[tuple[str, str, str], Decimal],
    actual: dict[tuple[str, str], Decimal],
) -> Decimal:
    for key in ("fund", "budget", "tracking"):
        if key in transaction.meta:
            raise RuleError(
                "TXN_TAG",
                f"交易级 `{key}` 不允许",
                f"把 `{key}` 移到对应分录下，缩进两格",
            )
    if transaction.flag == "P":
        raise RuleError(
            "PAD_UNSUPPORTED",
            "起算日之后出现补差指令生成的初始化交易",
            "把起算日移到初始化交易之后，或手工改成有用途的真实交易",
        )

    legs = _parse_legs(transaction, config.currency)
    roots = {leg.root for leg in legs}
    if roots == {"Assets", "Income"}:
        return _apply_income(legs, config, balances, actual)
    if roots == {"Assets"}:
        _apply_transfer(legs, balances, actual)
        return Decimal("0")
    raise RuleError(
        "SHAPE_UNSUPPORTED",
        f"里程碑 1 暂不支持这种交易形态：{' + '.join(sorted(roots))}",
        "先只处理工资和资产间划拨；其他形态留给下个里程碑",
    )


def _issue(transaction: Transaction, error: RuleError) -> Issue:
    at = transaction.source
    return Issue(
        code=error.code,
        at=at,
        problem=error.problem,
        evidence=f"{at}（{transaction.payee} {transaction.narration}）",
        fix=error.fix,
        after=error.after,
    )


def _pending(
    config,
    plan,
    start: date,
    end: date,
    as_of: date,
    issues: tuple[Issue, ...],
) -> Analysis:
    return Analysis(
        status="pending",
        config=config,
        plan=plan,
        period_start=start,
        period_end=end,
        as_of=as_of,
        balances=(),
        income_default=Decimal("0"),
        issues=issues,
    )


def compute(config_path: Path, month: str) -> Analysis:
    """读入三份输入，算出一个月的用途余额。"""

    config = load_config(Path(config_path))
    plan = load_plan(config.budgets)
    start, end, as_of = month_bounds(month)

    transactions, ledger_issues = load_ledger(config.ledger, config.cutover, as_of)
    if ledger_issues:
        return _pending(config, plan, start, end, as_of, ledger_issues)

    balances: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    actual: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    income_default = Decimal("0")
    issues: list[Issue] = []

    for transaction in transactions:
        try:
            income_default += _apply(transaction, config, balances, actual)
        except RuleError as error:
            issues.append(_issue(transaction, error))
            break

    if issues:
        return _pending(config, plan, start, end, as_of, tuple(issues))

    for (account, currency), actual_amount in actual.items():
        subject_total = sum(
            amount
            for (item_account, _subject, item_currency), amount in balances.items()
            if item_account == account and item_currency == currency
        )
        if subject_total != actual_amount:
            raise RuntimeError(
                f"内部对账失败：{account} {currency} 账户余额 {actual_amount}，用途合计 {subject_total}"
            )

    rows = tuple(
        BalanceRow(account=account, subject=subject, currency=currency, amount=amount)
        for (account, subject, currency), amount in sorted(balances.items())
        if amount != 0
    )
    return Analysis(
        status="certified",
        config=config,
        plan=plan,
        period_start=start,
        period_end=end,
        as_of=as_of,
        balances=rows,
        income_default=income_default,
        issues=(),
    )
