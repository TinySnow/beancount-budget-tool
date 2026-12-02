"""读取并校验 `budget.yml`（内容化配置）。

支持按年/按场景拆分：

```yaml
include:
  - budget-2025.yml
  - budget-2026.yml
```

子文件与主文件合并后视为一份 `budget.yml`；同一周期键在多个文件里重复定义
直接报错，不按文件顺序悄悄覆盖。所有错误都尽量定位到「文件:行号」。
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import yaml

from .errors import InputError
from .model import PeriodRule, Plan, Source, Target

_MONTH_OR_DATE = re.compile(r"^\d{4}-\d{2}(-\d{2})?$")
_AMOUNT = re.compile(r"^\d+(?:\.\d+)?$")
_TOP_KEYS = {"include", "purposes", "periods"}


def _line(error: yaml.YAMLError) -> str:
    """从 PyYAML 异常里取出可读的行号提示。"""

    mark = getattr(error, "problem_mark", None)
    if mark is None:
        return ""
    return f"第 {mark.line + 1} 行"


def _walk_node(
    node: yaml.Node,
    path: tuple[str, ...],
    lines: dict[tuple[str, ...], int],
    raws: dict[tuple[str, ...], str],
    file_path: Path,
) -> None:
    """遍历 YAML 节点树，记录每个键的行号和标量原文。

    同时检测同一映射里的重复键：PyYAML 默认会静默保留最后一个，这里按需求
    直接报错并给出行号。
    """

    if isinstance(node, yaml.MappingNode):
        seen: dict[str, int] = {}
        for key_node, value_node in node.value:
            if not isinstance(key_node, yaml.ScalarNode):
                continue
            key = str(key_node.value)
            location = key_node.start_mark.line + 1
            if key in seen:
                raise InputError(
                    f"重复键 `{key}`（第 {seen[key]} 行和第 {location} 行重复）",
                    str(file_path),
                )
            seen[key] = location
            child = (*path, key)
            lines[child] = location
            _walk_node(value_node, child, lines, raws, file_path)
    elif isinstance(node, yaml.SequenceNode):
        for index, item in enumerate(node.value):
            _walk_node(item, (*path, str(index)), lines, raws, file_path)
    elif isinstance(node, yaml.ScalarNode):
        raws[path] = node.value


def _load_yaml(path: Path) -> tuple[dict, dict[tuple[str, ...], int], dict[tuple[str, ...], str]]:
    """读取一个 YAML 文件，返回数据、行号索引和标量原文索引。"""

    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"无法读取预算文件：{exc}", str(path)) from exc
    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        where = _line(exc)
        raise InputError(
            f"YAML 解析失败{f'（{where}）' if where else ''}：{exc}", str(path)
        ) from exc
    if node is None:
        raise InputError("预算文件是空文件", str(path))
    if not isinstance(data, dict):
        raise InputError("预算文件顶层必须是映射", str(path))
    lines: dict[tuple[str, ...], int] = {}
    raws: dict[tuple[str, ...], str] = {}
    _walk_node(node, (), lines, raws, path)
    return data, lines, raws


def _at(path: Path, lines: dict[tuple[str, ...], int], keys: tuple[str, ...]) -> Source:
    """把「键路径」翻译成 `文件:行号`，找不到行号时退化为文件本身。"""

    return Source(str(path), lines.get(keys, 0))


def _target(
    value: object,
    where: str,
    path: Path,
    source: Source,
    raw: str | None,
) -> Target:
    """把一个计划值解析成金额、null 或 not_assessed。"""

    if value is None:
        return Target("null")
    if value == "not_assessed":
        return Target("not_assessed")
    if isinstance(value, bool):
        raise InputError(f"`{where}` 不是有效金额", str(source))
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
    path: Path,
    lines: dict[tuple[str, ...], int],
    raws: dict[tuple[str, ...], str],
    keys: tuple[str, ...],
) -> dict[str, Target]:
    """解析一个科目的目标映射，逐项保留行号。"""

    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InputError(f"`{where}` 必须是映射", str(_at(path, lines, keys)))
    result: dict[str, Target] = {}
    for subject, raw_value in value.items():
        if not isinstance(subject, str) or not subject.strip():
            raise InputError(
                f"`{where}` 的科目名不能为空", str(_at(path, lines, keys))
            )
        child = (*keys, subject)
        source = _at(path, lines, child)
        result[subject.strip()] = _target(
            raw_value, f"{where}.{subject}", path, source, raws.get(child)
        )
    return result


def _parse_rules(
    data: dict,
    path: Path,
    lines: dict[tuple[str, ...], int],
    raws: dict[tuple[str, ...], str],
) -> list[PeriodRule]:
    """把当前文件的 `periods` 解析成规则列表。"""

    periods = data.get("periods")
    if periods is None:
        return []
    if not isinstance(periods, dict):
        raise InputError("`periods` 必须是映射", str(_at(path, lines, ("periods",))))
    rules: list[PeriodRule] = []
    for key, value in periods.items():
        if not isinstance(key, str):
            # 未加引号的 YYYY-MM-DD 会被 YAML 解析成日期对象，这里明确指出。
            raise InputError(
                "`periods` 的键必须加引号写成字符串（例如 '2026-03-07'）",
                str(path),
            )
        if not _MONTH_OR_DATE.fullmatch(key):
            raise InputError(
                f"`periods` 键格式不对：{key}（用 YYYY-MM-DD 或 YYYY-MM）",
                str(_at(path, lines, ("periods", key))),
            )
        if not isinstance(value, dict):
            raise InputError(
                f"`periods.{key}` 必须是映射",
                str(_at(path, lines, ("periods", key))),
            )
        unknown = set(value) - {"allocation_targets", "expense_targets"}
        if unknown:
            raise InputError(
                f"`periods.{key}` 未知字段：{', '.join(sorted(unknown))}",
                str(_at(path, lines, ("periods", key))),
            )
        if len(key) == 7 and "expense_targets" in value:
            raise InputError(
                f"月份键 `{key}` 不能写 expense_targets；请改用 YYYY-MM-DD 日期键",
                str(_at(path, lines, ("periods", key, "expense_targets"))),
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
                str(_at(path, lines, ("periods", key))),
            ) from exc

        rule_source = _at(path, lines, ("periods", key))
        rules.append(
            PeriodRule(
                key=key,
                date=rule_date,
                is_month=is_month,
                allocation=_targets(
                    value.get("allocation_targets"),
                    f"periods.{key}.allocation_targets",
                    path,
                    lines,
                    raws,
                    ("periods", key, "allocation_targets"),
                ),
                expense=_targets(
                    value.get("expense_targets"),
                    f"periods.{key}.expense_targets",
                    path,
                    lines,
                    raws,
                    ("periods", key, "expense_targets"),
                ),
                source=rule_source,
            )
        )
    return rules


def _parse_include(data: dict, path: Path, lines) -> tuple[Path, ...]:
    """解析 include 字段，返回按书写顺序排列的绝对路径。"""

    value = data.get("include")
    if value is None:
        return ()
    source = _at(path, lines, ("include",))
    if isinstance(value, str):
        raw_items = [value]
    elif isinstance(value, list) and all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raw_items = list(value)
    else:
        raise InputError(
            "`include` 必须是字符串路径或路径列表", str(source)
        )
    included: list[Path] = []
    for item in raw_items:
        child = Path(item)
        if not child.is_absolute():
            child = (path.parent / child).resolve()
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

    data, lines, raws = _load_yaml(path)
    unknown = set(data) - _TOP_KEYS
    if unknown:
        first = sorted(unknown)[0]
        raise InputError(
            f"预算文件未知字段：{', '.join(sorted(unknown))}",
            str(_at(path, lines, (first,))),
        )

    included = _parse_include(data, path, lines)
    purposes: list[str] = []
    rules: list[PeriodRule] = []
    # 先合并 include（按书写顺序），再合并主文件；语义与阅读顺序一致。
    for child in included:
        child_plan = load_plan(child, (*_chain, path))
        for name in child_plan.purposes:
            if name not in purposes:
                purposes.append(name)
        rules.extend(child_plan.rules)

    main_purposes = data.get("purposes")
    if main_purposes is not None:
        if not isinstance(main_purposes, list) or not all(
            isinstance(item, str) and item.strip() for item in main_purposes
        ):
            raise InputError(
                "`purposes` 必须是非空字符串列表",
                str(_at(path, lines, ("purposes",))),
            )
        for item in main_purposes:
            name = item.strip()
            if name not in purposes:
                purposes.append(name)
    rules.extend(_parse_rules(data, path, lines, raws))

    by_key: dict[str, Source | None] = {}
    for rule in rules:
        previous = by_key.get(rule.key)
        source_text = str(rule.source) if rule.source is not None else "未知文件"
        if previous is not None:
            raise InputError(
                f"周期键 `{rule.key}` 重复定义：{previous} 和 {source_text}；"
                "不按文件顺序覆盖",
                source_text,
            )
        by_key[rule.key] = rule.source
    if not rules:
        raise InputError(
            "`periods` 必须是非空映射（或通过 include 引入至少一个周期）",
            str(path),
        )

    rules.sort(key=lambda rule: (rule.date, 0 if rule.is_month else 1, rule.key))
    return Plan(path=path, purposes=tuple(purposes), rules=tuple(rules))
