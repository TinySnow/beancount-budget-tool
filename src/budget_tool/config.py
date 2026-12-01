"""读取并校验 `config.yml`。

config.yml 负责“这个账本怎么读”和运行参数：
- `ledger`：账本路径、起算日、账户声明、期初拆分；
- `defaults` / `cycle` / `report` / `cache` / `debug`：程序运行口径。

预算计划放在 `budget.yml`，不在这里。
"""

from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import yaml

from .errors import InputError
from .model import AccountRule, Config, ConversionRule

_TOP_LEVEL = {"ledger", "budgets", "defaults", "cycle", "report", "cache", "debug"}
_LEDGER_KEYS = {"path", "cutover", "accounts", "opening", "conversions"}
_DEFAULT_KEYS = {
    "income_purpose",
    "expense_purpose",
    "expense_category",
    "income_category",
}
_ACCOUNT_KEYS = {"fund", "dibs", "debs", "payable", "kind", "auto_draw"}


def _read_yaml(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"无法读取配置文件：{exc}", str(path)) from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise InputError(f"YAML 解析失败：{exc}", str(path)) from exc
    if not isinstance(data, dict):
        raise InputError("配置文件顶层必须是映射", str(path))
    return data


def _required_text(data: dict, key: str, path: Path) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"字段 `{key}` 必须是非空字符串", str(path))
    return value.strip()


def _optional_text(data: dict, key: str, default: str | None, path: Path) -> str | None:
    value = data.get(key)
    if value is None:
        return default
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"字段 `{key}` 必须是非空字符串", str(path))
    return value.strip()


def _parse_accounts(ledger: dict, path: Path) -> dict[str, AccountRule]:
    raw_accounts = ledger.get("accounts") or {}
    if not isinstance(raw_accounts, dict):
        raise InputError("`ledger.accounts` 必须是映射", str(path))
    accounts: dict[str, AccountRule] = {}
    for account, raw in raw_accounts.items():
        if not isinstance(account, str) or not account.startswith("Assets:"):
            raise InputError("`ledger.accounts` 的键必须是 Assets: 开头的账户", str(path))
        if not isinstance(raw, dict):
            raise InputError(f"账户 `{account}` 的规则必须是映射", str(path))
        unknown = set(raw) - _ACCOUNT_KEYS
        if unknown:
            raise InputError(
                f"账户 `{account}` 未知字段：{', '.join(sorted(unknown))}", str(path)
            )
        fund = _optional_text(raw, "fund", None, path)
        dibs = _optional_text(raw, "dibs", None, path)
        debs = _optional_text(raw, "debs", None, path)
        kind = raw.get("kind", "balance")
        if kind not in {"balance", "flow", "securities"}:
            raise InputError(
                f"账户 `{account}` 的 kind 只能是 balance、flow 或 securities", str(path)
            )
        auto_draw_raw = raw.get("auto_draw") or []
        if (
            not isinstance(auto_draw_raw, list)
            or not all(isinstance(value, str) and value.strip() for value in auto_draw_raw)
        ):
            raise InputError(
                f"账户 `{account}` 的 auto_draw 必须是非空字符串列表", str(path)
            )
        auto_draw = tuple(value.strip() for value in auto_draw_raw)
        payable = raw.get("payable", kind == "balance")
        if not isinstance(payable, bool):
            raise InputError(f"账户 `{account}` 的 payable 必须是布尔值", str(path))
        if kind in {"flow", "securities"} and payable:
            raise InputError(f"账户 `{account}` 不能设置 payable: true", str(path))
        if kind in {"flow", "securities"} and (dibs or debs):
            raise InputError(f"账户 `{account}` 不能配置 dibs/debs", str(path))
        if fund and (dibs or debs):
            raise InputError(
                f"账户 `{account}` 不要同时配置 fund 和 dibs/debs", str(path)
            )
        accounts[account] = AccountRule(
            fund=fund,
            dibs=dibs,
            debs=debs,
            payable=payable,
            kind=kind,
            auto_draw=auto_draw,
        )
    return accounts


def _parse_conversions(ledger: dict, path: Path) -> tuple[ConversionRule, ...]:
    raw = ledger.get("conversions") or []
    if not isinstance(raw, list):
        raise InputError("`ledger.conversions` 必须是列表", str(path))
    rules: list[ConversionRule] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise InputError(f"`ledger.conversions[{index}]` 必须是映射", str(path))
        unknown = set(item) - {
            "symbols", "match", "fee_fund", "interest_fund", "mode", "start"
        }
        if unknown:
            raise InputError(
                f"`ledger.conversions[{index}]` 未知字段：{', '.join(sorted(unknown))}",
                str(path),
            )
        mode = item.get("mode", "preserve_principal")
        if mode != "preserve_principal":
            raise InputError(
                f"`ledger.conversions[{index}].mode` 目前只支持 preserve_principal",
                str(path),
            )
        symbols = item.get("symbols")
        if (
            not isinstance(symbols, list)
            or not symbols
            or not all(isinstance(value, str) and value.strip() for value in symbols)
        ):
            raise InputError(
                f"`ledger.conversions[{index}].symbols` 必须是非空字符串列表",
                str(path),
            )
        match = item.get("match")
        if (
            not isinstance(match, list)
            or not match
            or not all(isinstance(value, str) and value.strip() for value in match)
        ):
            raise InputError(
                f"`ledger.conversions[{index}].match` 必须是非空字符串列表",
                str(path),
            )
        fee_fund = _required_text(item, "fee_fund", path)
        interest_fund = _required_text(item, "interest_fund", path)
        start_raw = item.get("start")
        start = None
        if start_raw is not None:
            if not isinstance(start_raw, str):
                raise InputError(
                    f"`ledger.conversions[{index}].start` 必须是 YYYY-MM-DD",
                    str(path),
                )
            try:
                start = date.fromisoformat(start_raw)
            except ValueError as exc:
                raise InputError(
                    f"`ledger.conversions[{index}].start` 必须是 YYYY-MM-DD",
                    str(path),
                ) from exc
        rules.append(
            ConversionRule(
                symbols=tuple(value.strip() for value in symbols),
                match=tuple(value.strip() for value in match),
                fee_fund=fee_fund,
                interest_fund=interest_fund,
                start=start,
            )
        )
    return tuple(rules)


def _parse_opening(ledger: dict, path: Path) -> dict[tuple[str, str, str], Decimal]:
    raw = ledger.get("opening") or {}
    if not isinstance(raw, dict):
        raise InputError("`ledger.opening` 必须是映射", str(path))
    opening: dict[tuple[str, str, str], Decimal] = {}
    for account, currencies in raw.items():
        if not isinstance(account, str) or not account.startswith("Assets:"):
            raise InputError("`ledger.opening` 的账户必须是 Assets: 开头", str(path))
        if not isinstance(currencies, dict):
            raise InputError(f"`ledger.opening.{account}` 必须是币种映射", str(path))
        for currency, subjects in currencies.items():
            if not isinstance(currency, str) or not currency.strip():
                raise InputError(f"`ledger.opening.{account}` 的币种必须是非空字符串", str(path))
            if not isinstance(subjects, dict):
                raise InputError(f"`ledger.opening.{account}.{currency}` 必须是用途映射", str(path))
            for subject, value in subjects.items():
                if not isinstance(subject, str) or not subject.strip():
                    raise InputError(f"`ledger.opening.{account}.{currency}` 的用途名不能为空", str(path))
                if isinstance(value, bool):
                    raise InputError(f"`ledger.opening.{account}.{currency}.{subject}` 不是金额", str(path))
                try:
                    amount = Decimal(str(value))
                except (InvalidOperation, ValueError) as exc:
                    raise InputError(
                        f"`ledger.opening.{account}.{currency}.{subject}` 不是有效金额", str(path)
                    ) from exc
                if not amount.is_finite():
                    raise InputError(
                        f"`ledger.opening.{account}.{currency}.{subject}` 不是有限金额", str(path)
                    )
                opening[(account, currency, subject)] = amount
    return opening


def load_config(path: Path) -> Config:
    """读取 config.yml，返回只读配置。"""

    path = Path(path).resolve()
    data = _read_yaml(path)

    unknown = set(data) - _TOP_LEVEL
    if unknown:
        raise InputError(f"未知配置字段：{', '.join(sorted(unknown))}", str(path))

    ledger_data = data.get("ledger")
    if not isinstance(ledger_data, dict):
        raise InputError("`ledger` 必须是映射，包含 path/cutover/accounts/opening", str(path))
    unknown = set(ledger_data) - _LEDGER_KEYS
    if unknown:
        raise InputError(
            f"`ledger` 未知字段：{', '.join(sorted(unknown))}", str(path)
        )

    ledger_raw = _required_text(ledger_data, "path", path)
    budgets_raw = _required_text(data, "budgets", path)
    ledger = Path(ledger_raw)
    budgets = Path(budgets_raw)
    if not ledger.is_absolute():
        ledger = (path.parent / ledger).resolve()
    if not budgets.is_absolute():
        budgets = (path.parent / budgets).resolve()
    if not ledger.is_file():
        raise InputError("账本文件不存在", str(ledger))
    if not budgets.is_file():
        raise InputError("预算文件不存在", str(budgets))

    cutover_raw = ledger_data.get("cutover")
    if isinstance(cutover_raw, date):
        raise InputError("`ledger.cutover` 必须用引号写成字符串", str(path))
    if not isinstance(cutover_raw, str):
        raise InputError("`ledger.cutover` 必须是 YYYY-MM-DD 字符串", str(path))
    try:
        cutover = date.fromisoformat(cutover_raw)
    except ValueError as exc:
        raise InputError("`ledger.cutover` 必须是 YYYY-MM-DD", str(path)) from exc
    if cutover.day != 1:
        raise InputError("`ledger.cutover` 必须是某月 1 日", str(path))

    defaults = data.get("defaults")
    if not isinstance(defaults, dict):
        raise InputError("`defaults` 必须是映射", str(path))
    unknown = set(defaults) - _DEFAULT_KEYS
    if unknown:
        raise InputError(f"`defaults` 未知字段：{', '.join(sorted(unknown))}", str(path))
    income_purpose = _optional_text(defaults, "income_purpose", "已收入资金", path)
    expense_purpose = _optional_text(defaults, "expense_purpose", "待支出资金", path)
    expense_category = _required_text(defaults, "expense_category", path)
    income_category = _optional_text(defaults, "income_category", income_purpose, path)

    cycle = data.get("cycle") or {}
    if not isinstance(cycle, dict):
        raise InputError("`cycle` 必须是映射", str(path))
    unknown = set(cycle) - {"mode"}
    if unknown:
        raise InputError(f"`cycle` 未知字段：{', '.join(sorted(unknown))}", str(path))
    cycle_mode = cycle.get("mode", "month")
    if cycle_mode not in {"month", "salary"}:
        raise InputError("`cycle.mode` 只能是 month 或 salary", str(path))

    report = data.get("report")
    if not isinstance(report, dict):
        raise InputError("`report` 必须是映射", str(path))
    unknown = set(report) - {"currency"}
    if unknown:
        raise InputError(f"`report` 未知字段：{', '.join(sorted(unknown))}", str(path))
    currency = _required_text(report, "currency", path)

    accounts = _parse_accounts(ledger_data, path)
    opening = _parse_opening(ledger_data, path)
    conversions = _parse_conversions(ledger_data, path)
    for account in opening:
        rule = accounts.get(account)
        if rule is not None and rule.kind in {"flow", "securities"}:
            raise InputError(f"账户 `{account}` 暂不支持填写期初", str(path))

    debug = data.get("debug", False)
    if not isinstance(debug, bool):
        raise InputError("`debug` 必须是布尔值", str(path))

    return Config(
        path=path,
        ledger=ledger,
        budgets=budgets,
        cutover=cutover,
        income_purpose=income_purpose or "已收入资金",
        expense_purpose=expense_purpose or "待支出资金",
        expense_category=expense_category,
        income_category=income_category or income_purpose or "已收入资金",
        cycle_mode=str(cycle_mode),
        currency=currency,
        accounts=accounts,
        opening=opening,
        conversions=conversions,
        debug=debug,
    )
