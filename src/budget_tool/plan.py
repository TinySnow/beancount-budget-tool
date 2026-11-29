"""读取并校验 `budget.yml`。

里程碑 1 只用周期键定位报告范围，不计算计划金额；但会把明显非法的
周期键（未加引号的日期、月份键写上限）先拦住。
"""

import re
from pathlib import Path

import yaml

from .errors import InputError
from .model import Plan

_MONTH_OR_DATE = re.compile(r"^\d{4}-\d{2}(-\d{2})?$")


def load_plan(path: Path) -> Plan:
    """读取 budget.yml，返回只读计划。"""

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
        raise InputError("里程碑 1 暂不支持 budget.yml 的 include", str(path))

    purposes = data.get("purposes")
    if purposes is not None:
        if not isinstance(purposes, list) or not all(
            isinstance(item, str) and item.strip() for item in purposes
        ):
            raise InputError("`purposes` 必须是非空字符串列表", str(path))

    periods = data.get("periods")
    if not isinstance(periods, dict) or not periods:
        raise InputError("`periods` 必须是非空映射", str(path))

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

    return Plan(path=path, periods=periods)
