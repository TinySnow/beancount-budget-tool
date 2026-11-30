"""待审诊断和期初/账户声明检查。"""

from __future__ import annotations


from collections import defaultdict
from datetime import date
from decimal import Decimal

from .errors import RuleError
from .ledger import Transaction
from .model import Issue, Source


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
                if account == posting.account
                and currency == posting.currency
                and amount != 0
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


