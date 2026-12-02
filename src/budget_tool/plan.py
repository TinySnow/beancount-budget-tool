"""读取并校验 `budget.yml`（内容化配置）。

支持按年/按场景拆分：

```yaml
include:
  - budget-2025.yml
  - budget-2026.yml
```

子文件与主文件合并后视为一份 `budget.yml`；同一周期键在多个文件里重复定义
直接报错，不按文件顺序悄悄覆盖。所有错误都定位到「文件:行号」。
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from .errors import InputError
from .model import PeriodRule, Plan, Target
from .yaml_strict import YamlDocument, load_mapping

_MONTH_OR_DATE = re.compile(r"^\d{4}-\d{2}(-\d{2})?$")
_AMOUNT = re.compile(r"^\d+(?:\.\d+)?$")
_TOP_KEYS = {"include", "purposes", "periods"}


def _target(value: object, where: str, doc: YamlDocument, keys: tuple[str, ...]) -> Target:
    """把一个计划值解析成金额、null 或 not_assessed。"""

    source = doc.at(*keys)
    if value is None:
        return Target("null")
    if value == "not_assessed":
        return Target("not_assessed")
    if isinstance(value, bool):
        raise InputError(f"`{where}` 不是有效金额", str(source))
    raw = doc.raw(*keys)
    token = (raw if raw is not None else str(value)).strip()
    if token.startswith("-"):
        raise InputError(f"`{where}` 必须是非负数", str(source))
    if not _AMOUNT.fullmatch(token):
        raise InputError(
            f"`{where}` 只能是十进制数或带引号的字符串；不接受表达式、"
            "科学计数法或千分位",
            str(source),
        )
    amount = Decimal(token)
    if not amount.is_finite():
        raise InputError(f"`{where}` 必须是有限金额", str(source))
    return Target("amount", amount)


def _targets(
    value: object,
    where: str,
    doc: YamlDocument,
    keys: tuple[str, ...],
) -> dict[str, Target]:
    """解析一个科目的目标映射，逐项保留行号。"""

    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InputError(f"`{where}` 必须是映射", str(doc.at(*keys)))
    result: dict[str, Target] = {}
    for subject, raw_value in value.items():
        if not isinstance(subject, str) or not subject.strip():
            raise InputError(f"`{where}` 的科目名不能为空", str(doc.at(*keys)))
        child = (*keys, subject)
        result[subject.strip()] = _target(
            raw_value, f"{where}.{subject}", doc, child
        )
    return result


def _parse_rules(doc: YamlDocument) -> list[PeriodRule]:
    """把当前文件的 `periods` 解析成规则列表。"""

    periods = doc.data.get("periods")
    if periods is None:
        return []
    if not isinstance(periods, dict):
        raise InputError("`periods` 必须是映射", str(doc.at("periods")))
    rules: list[PeriodRule] = []
    for key, value in periods.items():
        if not isinstance(key, str):
            # 未加引号的 YYYY-MM-DD 会被 YAML 解析成日期对象，这里明确指出。
            raise InputError(
                "`periods` 的键必须加引号写成字符串（例如 '2026-03-07'）",
                str(doc.at("periods")),
            )
        if not _MONTH_OR_DATE.fullmatch(key):
            raise InputError(
                f"`periods` 键格式不对：{key}（用 YYYY-MM-DD 或 YYYY-MM）",
                str(doc.at("periods", key)),
            )
        if not isinstance(value, dict):
            raise InputError(
                f"`periods.{key}` 必须是映射", str(doc.at("periods", key))
            )
        unknown = set(value) - {"allocation_targets", "expense_targets"}
        if unknown:
            raise InputError(
                f"`periods.{key}` 未知字段：{', '.join(sorted(unknown))}",
                str(doc.at("periods", key)),
            )
        if len(key) == 7 and "expense_targets" in value:
            raise InputError(
                f"月份键 `{key}` 不能写 expense_targets；请改用 YYYY-MM-DD 日期键",
                str(doc.at("periods", key, "expense_targets")),
            )

        is_month = len(key) == 7
        try:
            if is_month:
                year, month = (int(part) for part in key.split("-"))
                rule_date = date(year, month, 1)
            else:
                rule_date = date.fromisoformat(key)
        except ValueError as exc:
            raise InputError(
                f"`periods` 键不是有效日期：{key}",
                str(doc.at("periods", key)),
            ) from exc

        rules.append(
            PeriodRule(
                key=key,
                date=rule_date,
                is_month=is_month,
                allocation=_targets(
                    value.get("allocation_targets"),
                    f"periods.{key}.allocation_targets",
                    doc,
                    ("periods", key, "allocation_targets"),
                ),
                expense=_targets(
                    value.get("expense_targets"),
                    f"periods.{key}.expense_targets",
                    doc,
                    ("periods", key, "expense_targets"),
                ),
                source=doc.at("periods", key),
            )
        )
    return rules


def _parse_include(doc: YamlDocument) -> tuple[Path, ...]:
    """解析 include 字段，返回按书写顺序排列的绝对路径。"""

    value = doc.data.get("include")
    if value is None:
        return ()
    source = doc.at("include")
    if isinstance(value, str):
        raw_items = [value]
    elif isinstance(value, list) and all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raw_items = list(value)
    else:
        raise InputError("`include` 必须是字符串路径或路径列表", str(source))
    included: list[Path] = []
    for item in raw_items:
        child = Path(item)
        if not child.is_absolute():
            child = (doc.path.parent / child).resolve()
        if not child.is_file():
            raise InputError(f"include 的文件不存在：{child}", str(source))
        included.append(child)
    return tuple(included)


def load_plan(path: Path, _chain: tuple[Path, ...] = ()) -> Plan:
    """读取 budget.yml（含 include），返回按日期排序的计划条目。"""

    path = Path(path).resolve()
    if path in _chain:
        chain_text = " → ".join(str(item) for item in (*_chain, path))
        raise InputError(f"budget.yml 的 include 形成循环：{chain_text}", str(path))

    doc = load_mapping(path)
    unknown = set(doc.data) - _TOP_KEYS
    if unknown:
        first = sorted(unknown)[0]
        raise InputError(
            f"预算文件未知字段：{', '.join(sorted(unknown))}",
            str(doc.at(first)),
        )

    included = _parse_include(doc)
    purposes: list[str] = []
    rules: list[PeriodRule] = []
    # 先合并 include（按书写顺序），再合并主文件；语义与阅读顺序一致。
    for child in included:
        child_plan = load_plan(child, (*_chain, path))
        for name in child_plan.purposes:
            if name not in purposes:
                purposes.append(name)
        rules.extend(child_plan.rules)

    main_purposes = doc.data.get("purposes")
    if main_purposes is not None:
        if not isinstance(main_purposes, list) or not all(
            isinstance(item, str) and item.strip() for item in main_purposes
        ):
            raise InputError(
                "`purposes` 必须是非空字符串列表", str(doc.at("purposes"))
            )
        for item in main_purposes:
            name = item.strip()
            if name not in purposes:
                purposes.append(name)
    rules.extend(_parse_rules(doc))

    by_key: dict[str, str] = {}
    for rule in rules:
        source_text = str(rule.source) if rule.source is not None else "未知文件"
        previous = by_key.get(rule.key)
        if previous is not None:
            raise InputError(
                f"周期键 `{rule.key}` 重复定义：{previous} 和 {source_text}；"
                "不按文件顺序覆盖",
                source_text,
            )
        by_key[rule.key] = source_text
    if not rules:
        raise InputError(
            "`periods` 必须是非空映射（或通过 include 引入至少一个周期）",
            str(path),
        )

    rules.sort(key=lambda rule: (rule.date, 0 if rule.is_month else 1, rule.key))
    return Plan(path=path, purposes=tuple(purposes), rules=tuple(rules))
