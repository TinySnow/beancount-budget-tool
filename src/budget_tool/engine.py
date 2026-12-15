"""计算入口：周期、快照、交易分发和结果组装。"""

from calendar import monthrange
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from .chronology import order_same_day
from .allocation import _allocation_rows, _debs_cash, _limit_rows, _subject_totals
from .config import load_config
from .diagnostics import (
    _account_declaration_issues,
    _balance_details,
    _issue,
    _opening_issues,
)
from .errors import InputError, RuleError
from .facts import commit_facts, derive_facts
from .flow import handle_flow_transaction
from .handlers import (
    _apply_card_purchase,
    _apply_debt,
    _apply_expense,
    _apply_income,
    _apply_income_liability,
    _apply_pad,
    _apply_transfer,
)
from .legs import _account_kind, _add, parse_legs as _parse_legs
from .ledger import Transaction, load_ledger
from .model import (
    Analysis,
    BalanceWarning,
    BalanceRow,
    CapInfo,
    DebtRow,
    ExpenseRow,
    FlowBookEvent,
    FlowBookRow,
    Issue,
    LimitRow,
    RangeMovementRow,
    SecurityHoldingRow,
    SecurityLotEvent,
    SecurityRealizedRow,
    TrackingRow,
    UnbudgetedRow,
)
from .periods import cap_at, cycle_at
from .plan import load_plan
from .securities import _apply_securities
from .state import BalanceTrace, EngineState, TraceBalances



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






















































def _validate_transaction(transaction: Transaction) -> None:
    """校验交易级 metadata；所有交易形态（含流水/证券）都先过这一关。"""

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


def _apply_legs(
    legs,
    transaction: Transaction,
    config,
    state: EngineState,
) -> None:
    """按交易形态处理资产/用途/持仓；收入、消费、负债统计由 facts 投影。"""

    roots = {leg.root for leg in legs}
    if any(_account_kind(config, leg.account) == "securities" for leg in legs):
        _apply_securities(legs, transaction, config, state)
        return
    if roots == {"Assets", "Income"}:
        _apply_income(legs, transaction, config, state)
        return
    if roots == {"Assets", "Expenses"}:
        _apply_expense(legs, transaction, config, state)
        return
    if roots == {"Assets"}:
        _apply_transfer(legs, transaction, state, config.currency)
        return
    if roots in ({"Expenses", "Liabilities"}, {"Assets", "Expenses", "Liabilities"}):
        _apply_card_purchase(legs, transaction, config, state)
        return
    if roots == {"Assets", "Income", "Liabilities"}:
        _apply_income_liability(legs, transaction, config, state)
        return
    if roots == {"Assets", "Liabilities"}:
        _apply_debt(legs, transaction, config, state)
        return
    raise RuleError(
        "SHAPE_UNSUPPORTED",
        f"里程碑 2.5 暂不支持这种交易形态：{' + '.join(sorted(roots))}",
        "先处理工资、消费、刷卡、还款、借入和资产间划拨；证券留给后面里程碑",
    )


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


def _range_bound(value: str, *, is_end: bool) -> date:
    """解析区间端点：YYYY-MM 按月初/月末展开，YYYY-MM-DD 精确。"""

    text = value.strip()
    try:
        if len(text) == 7:
            year, month = (int(part) for part in text.split("-", 1))
            if is_end:
                return date(year, month, monthrange(year, month)[1])
            return date(year, month, 1)
        if len(text) == 10:
            return date.fromisoformat(text)
    except (ValueError, TypeError) as exc:
        raise InputError("区间端点必须是 YYYY-MM 或 YYYY-MM-DD") from exc
    raise InputError("区间端点必须是 YYYY-MM 或 YYYY-MM-DD")


def _range_bounds(start_text: str, end_text: str) -> tuple[date, date]:
    start = _range_bound(start_text, is_end=False)
    end = _range_bound(end_text, is_end=True)
    if start > end:
        raise InputError("区间起点不能晚于终点")
    return start, end


def compute(
    config_path: Path,
    month: str | None = None,
    cycle_start: str | None = None,
    range_start: str | None = None,
    range_end: str | None = None,
    *,
    as_of_date: str | None = None,
    collect_all: bool = False,
    trace: list[BalanceTrace] | None = None,
    flow_trace: list[FlowBookEvent] | None = None,
    security_trace: list[SecurityLotEvent] | None = None,
) -> Analysis:
    """读入三份输入，算出月报或发薪周期报告。

    `collect_all=True` 用于待审巡检：跳过出问题的交易继续扫，尽量列出全部
    待审项；此时数字不可信，只用于补标签。

    `as_of_date` 把统计截止日提前到指定日期，用于「任意日期快照」和跨期
    查询。程序只会读到该日期为止的账本，绝不会用未来交易回填；日期晚于
    今天时按今天处理，避免看到不存在的数据。

    `range_start` / `range_end` 用于任意起止日期的区间报告（支持 YYYY-MM 或
    YYYY-MM-DD），与 month/cycle 互斥；区间报告不套用月度/周期限额与增值目标。
    """

    config = load_config(Path(config_path))
    plan = load_plan(config.budgets)
    requested_as_of: date | None = None
    if as_of_date is not None:
        try:
            requested_as_of = date.fromisoformat(as_of_date)
        except ValueError as exc:
            raise InputError("`--date` 必须是 YYYY-MM-DD") from exc

    if range_start is not None or range_end is not None:
        if range_start is None or range_end is None:
            raise InputError("区间报告必须同时提供 --from 和 --to")
        if month is not None or cycle_start is not None:
            raise InputError("--from/--to 与 --month/--cycle 只能选一组")
        start, end = _range_bounds(range_start, range_end)
        if end < config.cutover:
            raise InputError("区间结束日早于起算日", f"{range_end} < {config.cutover}")
        # 起算日之前只用于期初，区间报告从起算日开始。
        if start < config.cutover:
            start = config.cutover
        today = date.today()
        if start > today:
            raise InputError("这个区间还没有开始")
        as_of = min(end, today)
        if requested_as_of is not None:
            if requested_as_of < start:
                raise InputError("统计截止日不能早于区间起点", f"{as_of_date} < {start}")
            as_of = min(requested_as_of, end, today)
        mode = "range"
        cap = None
        period_end = end
    elif cycle_start is not None:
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
        if requested_as_of is not None:
            if requested_as_of < start:
                raise InputError(
                    "统计截止日不能早于周期起点", f"{as_of_date} < {cycle_start}"
                )
            as_of = min(requested_as_of, today)
            # 周期还没结束时，截止日不能越过周期起点之后。
            if end is not None:
                as_of = min(as_of, end)
        if as_of < start:
            raise InputError("这个周期还没有开始")
        mode = "salary"
        period_end = end if end is not None else as_of
    else:
        if month is None:
            raise InputError("请提供 --month 或 --cycle")
        start, end, as_of = month_bounds(month)
        if requested_as_of is not None:
            if requested_as_of < start:
                raise InputError(
                    "统计截止日不能早于报告月份的第一天", f"{as_of_date} < {start}"
                )
            as_of = min(requested_as_of, end, date.today())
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

    balance_records = TraceBalances(trace if trace is not None else [])
    state = EngineState(
        balances=balance_records,
        actual=defaultdict(Decimal),
        unbudgeted=defaultdict(Decimal),
        expenses=defaultdict(Decimal),
        tracking=defaultdict(Decimal),
        debts=defaultdict(Decimal),
        debt_totals={"borrowed": Decimal("0"), "repaid": Decimal("0")},
        events=[],
        mismatches=[],
        allocation_events=[],
        book=defaultdict(Decimal),
        flow_events=[],
        holdings={},
        realized={},
        security_events=[],
        conversion_contracts={},
    )
    balances = state.balances
    actual = state.actual
    for (account, currency, subject), amount in config.opening.items():
        _add(balances, account, subject, currency, amount)
    for (account, currency), amount in opening_actual.items():
        actual[(account, currency)] += amount
    # 只有查询需要逐笔流水；警告快照在任何模式下都启用。
    balance_records.enabled = trace is not None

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
    elif mode == "month":
        month_windows = [(start, start, as_of)]
    else:
        # 区间报告不做按月 allocation 目标考核；但仍需要区间起点的余额快照。
        month_windows = []

    boundaries: set[date] = {window_start for _month, window_start, _end in month_windows}
    if mode == "range":
        boundaries.add(start)
    for _month, _window_start, window_end in month_windows:
        if window_end < as_of:
            boundaries.add(_next_month_start(window_end))
    pending_boundaries = sorted(boundaries)
    snapshots: dict[date, dict[tuple[str, str, str], Decimal]] = {}
    while pending_boundaries and pending_boundaries[0] <= config.cutover:
        boundary = pending_boundaries.pop(0)
        snapshots[boundary] = dict(balances)

    unbudgeted = state.unbudgeted
    book = state.book
    allocation_events = state.allocation_events
    flow_events = state.flow_events
    mismatches = state.mismatches
    holdings = state.holdings
    realized = state.realized
    debts = state.debts
    events = state.events
    issues: list[Issue] = []
    warnings: list[BalanceWarning] = []

    cap_start_debs: Decimal | None = None
    if cap is not None and cap.start <= config.cutover:
        cap_start_debs = _debs_cash(balances, config)

    for transaction in transactions:
        while pending_boundaries and pending_boundaries[0] <= transaction.date:
            boundary = pending_boundaries.pop(0)
            snapshots[boundary] = dict(balances)
        if cap is not None and cap_start_debs is None and transaction.date >= cap.start:
            cap_start_debs = _debs_cash(balances, config)
        if isinstance(balances, TraceBalances):
            balances.begin_transaction(
                transaction.date,
                transaction.source,
                f"{transaction.payee} {transaction.narration}".strip(),
            )
        try:
            _validate_transaction(transaction)
            if not any(posting.number != 0 for posting in transaction.postings):
                # 账本里的 0 元活动赠送等交易是空操作，不参与预算，也不报错。
                continue
            if transaction.flag == "P":
                _apply_pad(transaction, config, state)
                continue
            legs = _parse_legs(transaction, config.currency, config)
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
                commit_facts(
                    derive_facts(transaction, legs, config), config, state
                )
                if isinstance(balances, TraceBalances):
                    warnings.extend(balances.collect_warnings(transaction))
                continue
            _apply_legs(legs, transaction, config, state)
            commit_facts(derive_facts(transaction, legs, config), config, state)
        except RuleError as error:
            if isinstance(balances, TraceBalances):
                # 失败交易可能只改了一半状态，不生成警告，但结束本次快照。
                balances.in_transaction = False
            issues.append(
                _issue(
                    transaction,
                    error,
                    _balance_details(transaction, balances, holdings),
                )
            )
            if not collect_all:
                break
        else:
            if isinstance(balances, TraceBalances):
                warnings.extend(balances.collect_warnings(transaction))

    if flow_trace is not None:
        flow_trace.extend(state.flow_events)
    if security_trace is not None:
        security_trace.extend(state.security_events)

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

    range_movements: tuple[RangeMovementRow, ...] = ()
    if mode == "range":
        start_balances = snapshots.get(start)
        if start_balances is None:
            raise RuntimeError(f"内部错误：缺少区间起点 {start} 的余额快照")
        start_totals = _subject_totals(start_balances, config.currency)
        end_totals = _subject_totals(balances, config.currency)
        adjustments: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
        for day, subject, currency, amount in allocation_events:
            if start <= day <= as_of:
                adjustments[(subject, currency)] += amount
        range_movements = tuple(
            RangeMovementRow(
                subject=subject,
                currency=config.currency,
                opening=start_totals.get(subject, Decimal("0")),
                closing=end_totals.get(subject, Decimal("0")),
                net_allocation=(
                    end_totals.get(subject, Decimal("0"))
                    - start_totals.get(subject, Decimal("0"))
                    + adjustments.get((subject, config.currency), Decimal("0"))
                ),
            )
            for subject in sorted(set(start_totals) | set(end_totals))
        )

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
        warnings=tuple(w for w in warnings if start <= w.date <= as_of),
        securities_lots=tuple(state.security_events),
        range_movements=range_movements,
    )