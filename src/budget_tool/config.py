"""读取并校验 `config.yml`（结构化配置）。

config.yml 负责“这个账本怎么读”和运行参数：
- `ledger`：账本路径、起算日、账户声明、期初拆分、本金保全转换；
- `defaults` / `cycle` / `report` / `cache` / `debug`：程序运行口径。

预算计划放在 `budget.yml`，不在这里。所有错误都定位到「文件:行号」。
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from .errors import InputError
from .model import AccountRule, Config, ConversionRule
from .yaml_strict import YamlDocument, load_mapping

_TOP_LEVEL = {"ledger", "budgets", "defaults", "cycle", "report", "cache", "debug"}
_LEDGER_KEYS = {"path", "cutover", "accounts", "opening", "conversions"}
_DEFAULT_KEYS = {
    "income_purpose",
    "expense_purpose",
    "expense_category",
    "income_category",
}
_ACCOUNT_KEYS = {"fund", "dibs", "debs", "payable", "kind", "auto_draw"}
_CACHE_KEYS = {"enabled", "dir"}
_AMOUNT = re.compile(r"^-?\d+(?:\.\d+)?$")


def _required_text(
    mapping: dict,
    key: str,
    where: str,
    doc: YamlDocument,
    prefix: tuple[str, ...],
) -> str:
    """读取必填的非空字符串字段。"""

    value = mapping.get(key)
    source = doc.at(*prefix, key)
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"字段 `{where}` 必须是非空字符串", str(source))
    return value.strip()


def _optional_text(
    mapping: dict,
    key: str,
    where: str,
    doc: YamlDocument,
    prefix: tuple[str, ...],
    default: str | None,
) -> str | None:
    """读取可选的字符串字段；未写时返回默认值。"""

    value = mapping.get(key)
    if value is None:
        return default
    source = doc.at(*prefix, key)
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"字段 `{where}` 必须是非空字符串", str(source))
    return value.strip()


def _parse_accounts(doc: YamlDocument, ledger: dict) -> dict[str, AccountRule]:
    """解析 `ledger.accounts`。"""

    raw_accounts = ledger.get("accounts") or {}
    if not isinstance(raw_accounts, dict):
        raise InputError("`ledger.accounts` 必须是映射", str(doc.at("ledger", "accounts")))
    accounts: dict[str, AccountRule] = {}
    for account, raw in raw_accounts.items():
        base = ("ledger", "accounts", str(account))
        if not isinstance(account, str) or not account.startswith("Assets:"):
            raise InputError(
                "`ledger.accounts` 的键必须是 Assets: 开头的账户",
                str(doc.at("ledger", "accounts")),
            )
        source = doc.at(*base)
        if not isinstance(raw, dict):
            raise InputError(f"账户 `{account}` 的规则必须是映射", str(source))
        unknown = set(raw) - _ACCOUNT_KEYS
        if unknown:
            raise InputError(
                f"账户 `{account}` 未知字段：{', '.join(sorted(unknown))}",
                str(doc.at(*base, sorted(unknown)[0])),
            )
        fund = _optional_text(raw, "fund", f"ledger.accounts.{account}.fund", doc, base, None)
        dibs = _optional_text(raw, "dibs", f"ledger.accounts.{account}.dibs", doc, base, None)
        debs = _optional_text(raw, "debs", f"ledger.accounts.{account}.debs", doc, base, None)
        kind = raw.get("kind", "balance")
        if kind not in {"balance", "flow", "securities"}:
            raise InputError(
                f"账户 `{account}` 的 kind 只能是 balance、flow 或 securities",
                str(doc.at(*base, "kind")),
            )
        auto_draw_raw = raw.get("auto_draw") or []
        if not isinstance(auto_draw_raw, list) or not all(
            isinstance(value, str) and value.strip() for value in auto_draw_raw
        ):
            raise InputError(
                f"账户 `{account}` 的 auto_draw 必须是非空字符串列表",
                str(doc.at(*base, "auto_draw")),
            )
        auto_draw = tuple(value.strip() for value in auto_draw_raw)
        payable = raw.get("payable", kind == "balance")
        if not isinstance(payable, bool):
            raise InputError(
                f"账户 `{account}` 的 payable 必须是布尔值",
                str(doc.at(*base, "payable")),
            )
        if kind in {"flow", "securities"} and payable:
            raise InputError(
                f"账户 `{account}` 不能设置 payable: true", str(doc.at(*base, "payable"))
            )
        if kind in {"flow", "securities"} and (dibs or debs):
            raise InputError(
                f"账户 `{account}` 不能配置 dibs/debs", str(doc.at(*base))
            )
        if fund and (dibs or debs):
            raise InputError(
                f"账户 `{account}` 不要同时配置 fund 和 dibs/debs", str(doc.at(*base))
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


def _parse_conversions(doc: YamlDocument, ledger: dict) -> tuple[ConversionRule, ...]:
    """解析 `ledger.conversions`（本金保全型资产转换）。"""

    raw = ledger.get("conversions") or []
    if not isinstance(raw, list):
        raise InputError("`ledger.conversions` 必须是列表", str(doc.at("ledger", "conversions")))
    rules: list[ConversionRule] = []
    for index, item in enumerate(raw):
        base = ("ledger", "conversions", str(index))
        source = doc.at(*base)
        if not isinstance(item, dict):
            raise InputError(f"`ledger.conversions[{index}]` 必须是映射", str(source))
        unknown = set(item) - {
            "symbols", "match", "fee_fund", "interest_fund", "mode", "start"
        }
        if unknown:
            raise InputError(
                f"`ledger.conversions[{index}]` 未知字段：{', '.join(sorted(unknown))}",
                str(doc.at(*base, sorted(unknown)[0])),
            )
        mode = item.get("mode", "preserve_principal")
        if mode != "preserve_principal":
            raise InputError(
                f"`ledger.conversions[{index}].mode` 目前只支持 preserve_principal",
                str(doc.at(*base, "mode")),
            )
        symbols = item.get("symbols")
        if (
            not isinstance(symbols, list)
            or not symbols
            or not all(isinstance(value, str) and value.strip() for value in symbols)
        ):
            raise InputError(
                f"`ledger.conversions[{index}].symbols` 必须是非空字符串列表",
                str(doc.at(*base, "symbols")),
            )
        match = item.get("match")
        if (
            not isinstance(match, list)
            or not match
            or not all(isinstance(value, str) and value.strip() for value in match)
        ):
            raise InputError(
                f"`ledger.conversions[{index}].match` 必须是非空字符串列表",
                str(doc.at(*base, "match")),
            )
        fee_fund = _required_text(
            item, "fee_fund", f"ledger.conversions[{index}].fee_fund", doc, base
        )
        interest_fund = _required_text(
            item, "interest_fund", f"ledger.conversions[{index}].interest_fund", doc, base
        )
        start_raw = item.get("start")
        start = None
        if start_raw is not None:
            if not isinstance(start_raw, str):
                raise InputError(
                    f"`ledger.conversions[{index}].start` 必须是 YYYY-MM-DD",
                    str(doc.at(*base, "start")),
                )
            try:
                start = date.fromisoformat(start_raw)
            except ValueError as exc:
                raise InputError(
                    f"`ledger.conversions[{index}].start` 必须是 YYYY-MM-DD",
                    str(doc.at(*base, "start")),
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


def _opening_amount(value: object, raw: str | None, doc: YamlDocument, keys) -> Decimal:
    """解析期初金额：只接受十进制字面量或带引号的字符串。"""

    source = doc.at(*keys)
    if isinstance(value, bool):
        raise InputError("期初金额不能是布尔值", str(source))
    token = (raw if raw is not None else str(value)).strip()
    if not _AMOUNT.fullmatch(token):
        raise InputError(
            "期初金额只能是十进制数或带引号的字符串；不接受表达式、"
            "科学计数法或千分位",
            str(source),
        )
    amount = Decimal(token)
    if not amount.is_finite():
        raise InputError("期初金额必须是有限金额", str(source))
    return amount


def _parse_opening(doc: YamlDocument, ledger: dict) -> dict[tuple[str, str, str], Decimal]:
    """解析 `ledger.opening` 的用途拆分。"""

    raw = ledger.get("opening") or {}
    if not isinstance(raw, dict):
        raise InputError("`ledger.opening` 必须是映射", str(doc.at("ledger", "opening")))
    opening: dict[tuple[str, str, str], Decimal] = {}
    for account, currencies in raw.items():
        base = ("ledger", "opening", str(account))
        if not isinstance(account, str) or not account.startswith("Assets:"):
            raise InputError(
                "`ledger.opening` 的账户必须是 Assets: 开头",
                str(doc.at("ledger", "opening")),
            )
        if not isinstance(currencies, dict):
            raise InputError(
                f"`ledger.opening.{account}` 必须是币种映射", str(doc.at(*base))
            )
        for currency, subjects in currencies.items():
            currency_base = (*base, str(currency))
            if not isinstance(currency, str) or not currency.strip():
                raise InputError(
                    f"`ledger.opening.{account}` 的币种必须是非空字符串",
                    str(doc.at(*base)),
                )
            if not isinstance(subjects, dict):
                raise InputError(
                    f"`ledger.opening.{account}.{currency}` 必须是用途映射",
                    str(doc.at(*currency_base)),
                )
            for subject, value in subjects.items():
                subject_base = (*currency_base, str(subject))
                if not isinstance(subject, str) or not subject.strip():
                    raise InputError(
                        f"`ledger.opening.{account}.{currency}` 的用途名不能为空",
                        str(doc.at(*currency_base)),
                    )
                opening[(account, currency, subject)] = _opening_amount(
                    value, doc.raw(*subject_base), doc, subject_base
                )
    return opening


def load_config(path: Path) -> Config:
    """读取 config.yml，返回只读配置。"""

    doc = load_mapping(path)
    data = doc.data
    unknown = set(data) - _TOP_LEVEL
    if unknown:
        first = sorted(unknown)[0]
        raise InputError(
            f"未知配置字段：{', '.join(sorted(unknown))}", str(doc.at(first))
        )

    ledger_data = data.get("ledger")
    if not isinstance(ledger_data, dict):
        raise InputError(
            "`ledger` 必须是映射，包含 path/cutover/accounts/opening",
            str(doc.at("ledger")),
        )
    unknown = set(ledger_data) - _LEDGER_KEYS
    if unknown:
        raise InputError(
            f"`ledger` 未知字段：{', '.join(sorted(unknown))}",
            str(doc.at("ledger", sorted(unknown)[0])),
        )

    ledger_raw = _required_text(ledger_data, "path", "ledger.path", doc, ("ledger",))
    budgets_raw = _required_text(data, "budgets", "budgets", doc, ())
    ledger = Path(ledger_raw)
    budgets = Path(budgets_raw)
    if not ledger.is_absolute():
        ledger = (doc.path.parent / ledger).resolve()
    if not budgets.is_absolute():
        budgets = (doc.path.parent / budgets).resolve()
    if not ledger.is_file():
        raise InputError("账本文件不存在", str(doc.at("ledger", "path")))
    if not budgets.is_file():
        raise InputError("预算文件不存在", str(doc.at("budgets")))

    cutover_raw = ledger_data.get("cutover")
    if isinstance(cutover_raw, date):
        raise InputError(
            "`ledger.cutover` 必须用引号写成字符串", str(doc.at("ledger", "cutover"))
        )
    if not isinstance(cutover_raw, str):
        raise InputError(
            "`ledger.cutover` 必须是 YYYY-MM-DD 字符串",
            str(doc.at("ledger", "cutover")),
        )
    try:
        cutover = date.fromisoformat(cutover_raw)
    except ValueError as exc:
        raise InputError(
            "`ledger.cutover` 必须是 YYYY-MM-DD", str(doc.at("ledger", "cutover"))
        ) from exc
    if cutover.day != 1:
        raise InputError(
            "`ledger.cutover` 必须是某月 1 日", str(doc.at("ledger", "cutover"))
        )

    defaults = data.get("defaults")
    if not isinstance(defaults, dict):
        raise InputError("`defaults` 必须是映射", str(doc.at("defaults")))
    unknown = set(defaults) - _DEFAULT_KEYS
    if unknown:
        raise InputError(
            f"`defaults` 未知字段：{', '.join(sorted(unknown))}",
            str(doc.at("defaults", sorted(unknown)[0])),
        )
    income_purpose = _optional_text(
        defaults, "income_purpose", "defaults.income_purpose", doc, ("defaults",), "已收入资金"
    )
    expense_purpose = _optional_text(
        defaults, "expense_purpose", "defaults.expense_purpose", doc, ("defaults",), "待支出资金"
    )
    expense_category = _required_text(
        defaults, "expense_category", "defaults.expense_category", doc, ("defaults",)
    )
    income_category = _optional_text(
        defaults,
        "income_category",
        "defaults.income_category",
        doc,
        ("defaults",),
        income_purpose,
    )

    cycle = data.get("cycle") or {}
    if not isinstance(cycle, dict):
        raise InputError("`cycle` 必须是映射", str(doc.at("cycle")))
    unknown = set(cycle) - {"mode"}
    if unknown:
        raise InputError(
            f"`cycle` 未知字段：{', '.join(sorted(unknown))}",
            str(doc.at("cycle", sorted(unknown)[0])),
        )
    cycle_mode = cycle.get("mode", "month")
    if cycle_mode not in {"month", "salary"}:
        raise InputError(
            "`cycle.mode` 只能是 month 或 salary", str(doc.at("cycle", "mode"))
        )

    report = data.get("report")
    if not isinstance(report, dict):
        raise InputError("`report` 必须是映射", str(doc.at("report")))
    unknown = set(report) - {"currency"}
    if unknown:
        raise InputError(
            f"`report` 未知字段：{', '.join(sorted(unknown))}",
            str(doc.at("report", sorted(unknown)[0])),
        )
    currency = _required_text(report, "currency", "report.currency", doc, ("report",))

    cache_enabled = False
    cache_dir: Path | None = None
    cache = data.get("cache")
    if cache is not None:
        if not isinstance(cache, dict):
            raise InputError("`cache` 必须是映射", str(doc.at("cache")))
        unknown = set(cache) - _CACHE_KEYS
        if unknown:
            raise InputError(
                f"`cache` 未知字段：{', '.join(sorted(unknown))}",
                str(doc.at("cache", sorted(unknown)[0])),
            )
        cache_enabled = cache.get("enabled", False)
        if not isinstance(cache_enabled, bool):
            raise InputError(
                "`cache.enabled` 必须是布尔值", str(doc.at("cache", "enabled"))
            )
        cache_dir_raw = cache.get("dir")
        if cache_dir_raw is not None:
            if not isinstance(cache_dir_raw, str) or not cache_dir_raw.strip():
                raise InputError(
                    "`cache.dir` 必须是路径字符串", str(doc.at("cache", "dir"))
                )
            cache_dir = Path(cache_dir_raw).expanduser()

    accounts = _parse_accounts(doc, ledger_data)
    opening = _parse_opening(doc, ledger_data)
    conversions = _parse_conversions(doc, ledger_data)
    for account in opening:
        rule = accounts.get(account)
        if rule is not None and rule.kind in {"flow", "securities"}:
            raise InputError(
                f"账户 `{account}` 暂不支持填写期初",
                str(doc.at("ledger", "opening", account)),
            )

    debug = data.get("debug", False)
    if not isinstance(debug, bool):
        raise InputError("`debug` 必须是布尔值", str(doc.at("debug")))

    return Config(
        path=doc.path,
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
        cache_enabled=cache_enabled,
        cache_dir=cache_dir,
    )
