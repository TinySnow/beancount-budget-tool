"""读取并校验 `budget.yml`。"""

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import yaml

from .errors import InputError
from .model import PeriodRule, Plan, Target

_MONTH_OR_DATE = re.compile(r"^\d{4}-\d{2}(-\d{2})?$")


def _target(value: object, where: str, path: Path) -> Target:
    """把一个计划值解析成金额、null 或 not_assessed。"""

    if value is None:
        return Target("null")
    if value == "not_assessed":
        return Target("not_assessed")
    if isinstance(value, bool):
        raise InputError(f"`{where}` 不是有效金额", str(path))
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise InputError(f"`{where}` 不是有效金额：{value!r}", str(path)) from exc
    if not amount.is_finite() or amount < 0:
        raise InputError(f"`{where}` 必须是非负有限数", str(path))
    return Target("amount", amount)


def _targets(value: object, where: str, path: Path) -> dict[str, Target]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InputError(f"`{where}` 必须是映射", str(path))
    result: dict[str, Target] = {}
    for subject, raw in value.items():
        if not isinstance(subject, str) or not subject.strip():
            raise InputError(f"`{where}` 的科目名不能为空", str(path))
        result[subject.strip()] = _target(raw, f"{where}.{subject}", path)
    return result


def load_plan(path: Path) -> Plan:
    """读取 budget.yml，返回按日期排序的计划条目。"""

    path = Path(path).resolve()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"无法读取预算文件：{exc}", str(path)) from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise InputError(f"YAML 解析失败：{exc}", str(path)) from exc
    if not isinstance(data, dict):
        raise InputError("预算文件顶层必须是映射", str(path))

    unknown = set(data) - {"purposes", "periods"}
    if unknown:
        raise InputError(f"预算文件未知字段：{', '.join(sorted(unknown))}", str(path))
    if "include" in data:
        raise InputError("当前里程碑暂不支持 budget.yml 的 include", str(path))

    purposes_raw = data.get("purposes")
    if purposes_raw is None:
        purposes: tuple[str, ...] = ()
    elif not isinstance(purposes_raw, list) or not all(
        isinstance(item, str) and item.strip() for item in purposes_raw
    ):
        raise InputError("`purposes` 必须是非空字符串列表", str(path))
    else:
        purposes = tuple(item.strip() for item in purposes_raw)

    periods = data.get("periods")
    if not isinstance(periods, dict) or not periods:
        raise InputError("`periods` 必须是非空映射", str(path))

    rules: list[PeriodRule] = []
    for key, value in periods.items():
        if not isinstance(key, str):
            raise InputError("`periods` 的键必须加引号写成字符串", str(path))
        if not _MONTH_OR_DATE.fullmatch(key):
            raise InputError(f"`periods` 键格式不对：{key}", str(path))
        if not isinstance(value, dict):
            raise InputError(f"`periods.{key}` 必须是映射", str(path))
        unknown = set(value) - {"allocation_targets", "expense_targets"}
        if unknown:
            raise InputError(
                f"`periods.{key}` 未知字段：{', '.join(sorted(unknown))}", str(path)
            )
        if len(key) == 7 and "expense_targets" in value:
            raise InputError(
                f"月份键 `{key}` 不能写 expense_targets；请改用 YYYY-MM-DD 日期键", str(path)
            )

        is_month = len(key) == 7
        try:
            if is_month:
                year, month = (int(part) for part in key.split("-"))
                rule_date = date(year, month, 1)
            else:
                rule_date = date.fromisoformat(key)
        except ValueError as exc:
            raise InputError(f"`periods` 键不是有效日期：{key}", str(path)) from exc

        rules.append(
            PeriodRule(
                key=key,
                date=rule_date,
                is_month=is_month,
                allocation=_targets(
                    value.get("allocation_targets"),
                    f"periods.{key}.allocation_targets",
                    path,
                ),
                expense=_targets(
                    value.get("expense_targets"),
                    f"periods.{key}.expense_targets",
                    path,
                ),
            )
        )

    rules.sort(key=lambda rule: (rule.date, 0 if rule.is_month else 1))
    return Plan(path=path, purposes=purposes, rules=tuple(rules))
