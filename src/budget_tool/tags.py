"""解析分录级标签。

支持的写法：

- `fund: "自由资金"`
- `fund: "电子产品 100，储蓄 200，旅游 300"`
- `fund: "投资1009，生活费5299.32"`
- `fund: "Other Usage:100"`
- `fund: "保险 400 元"`
- `tracking: "九月旅行，大额支出"`
- `tracking: "房租 400，水电气费 37.2"`（只写名字时取该分录会计金额）

冒号只用于“名称:金额”，连字符不作分隔符。
"""

import re
from decimal import Decimal, InvalidOperation

from .model import Slice, TrackingSlice

_SEPARATORS = re.compile(r"[,，|｜;；、]")
_PLAIN_AMOUNT = re.compile(r"^\d+(?:\.\d+)?$")
_COLON_TERM = re.compile(
    r"^(?P<name>.+?)\s*[:：]\s*(?P<amount>\d+(?:\.\d+)?)\s*(?:元|[¥￥])?$"
)
_TRAILING_AMOUNT = re.compile(
    r"^(?P<name>.*?)(?P<amount>\d+(?:\.\d+)?)\s*(?:元|[¥￥])?$"
)


def _amount(text: str, field: str, *, allow_zero: bool = False) -> Decimal:
    text = text.strip()
    if not _PLAIN_AMOUNT.fullmatch(text):
        raise ValueError(f"{field} 的金额必须是十进制正数：{text!r}")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{field} 的金额无法解析：{text!r}") from exc
    if allow_zero:
        if value < 0:
            raise ValueError(f"{field} 的金额不能是负数")
    elif value <= 0:
        raise ValueError(f"{field} 的切片金额必须大于 0")
    return value


def _term(
    term: str, field: str, *, allow_zero: bool = False
) -> tuple[str, Decimal | None]:
    """解析一项，返回（名称，金额或 None）。"""

    term = term.strip()
    if not term:
        raise ValueError(f"{field} 不能包含空项")

    colon = _COLON_TERM.fullmatch(term)
    if colon:
        name = colon.group("name").strip()
        if not name:
            raise ValueError(f"{field} 的名目不能为空")
        return name, _amount(colon.group("amount"), field, allow_zero=allow_zero)

    trailing = _TRAILING_AMOUNT.fullmatch(term)
    if trailing:
        name = trailing.group("name").strip()
        if not name:
            raise ValueError(f"{field} 的名目不能为空")
        return name, _amount(trailing.group("amount"), field, allow_zero=allow_zero)

    return term, None


def parse_tag(raw: object, field: str, total: Decimal) -> tuple[Slice, ...]:
    """把 `fund`/`budget` 原文解析成切片，并校验切片合计。"""

    if not isinstance(raw, str):
        raise ValueError(f"{field} 必须是字符串")
    text = raw.strip()
    if not text:
        raise ValueError(f"{field} 不能为空")
    if text == "-":
        return (Slice("-", total),)

    parts = [part.strip() for part in _SEPARATORS.split(text)]
    if parts and parts[-1] == "":
        parts.pop()  # 允许末尾多写一个分隔符
    if not parts or any(not part for part in parts):
        raise ValueError(f"{field} 不能包含空项")

    multi = len(parts) > 1
    slices: list[Slice] = []
    for part in parts:
        name, amount = _term(part, field)
        if name == "-":
            raise ValueError(f"{field} 的 `-` 只能单独使用")
        if amount is None:
            if multi:
                raise ValueError(f"{field} 的多切片每一项都要写金额：{part!r}")
            amount = total
        slices.append(Slice(name=name, amount=amount))

    # 同一分录里允许重复写同一个名目（真实账本出现过“投资1260，投资1009”），
    # 合并成一项，避免后续余额和向量比较出现两份同名切片。
    merged: dict[str, Decimal] = {}
    order: list[str] = []
    for item in slices:
        if item.name not in merged:
            order.append(item.name)
            merged[item.name] = Decimal("0")
        merged[item.name] += item.amount
    slices = [Slice(name=name, amount=merged[name]) for name in order]

    total_slices = sum((item.amount for item in slices), Decimal("0"))
    if total_slices != total:
        raise ValueError(
            f"{field} 的切片合计 {total_slices} 不等于分录金额 {total}，差 {total_slices - total}"
        )
    return tuple(slices)


def parse_tracking(
    raw: object, total: Decimal | None = None
) -> tuple[TrackingSlice, ...]:
    """解析 tracking 专题：名称必填，金额可选。

    - 只写名字：amount=None，之后按该分录的会计金额计（方向随分录符号）；
    - 写了金额：必须不大于该分录金额（`total`）；
    - 多个专题的显式金额互不约束，允许重叠、不要求和等于分录金额；
    - 分割符、名称:金额、金额后缀“元/¥/￥”与 fund/budget 完全一致。
    """

    if not isinstance(raw, str):
        raise ValueError("tracking 必须是字符串")
    text = raw.strip()
    if not text:
        raise ValueError("tracking 不能为空")
    if text == "-":
        return (TrackingSlice("-"),)
    parts = [part.strip() for part in _SEPARATORS.split(text)]
    if parts and parts[-1] == "":
        parts.pop()
    if not parts or any(not part for part in parts):
        raise ValueError("tracking 不能包含空项")
    items: list[TrackingSlice] = []
    for part in parts:
        name, amount = _term(part, "tracking", allow_zero=True)
        if name == "-":
            raise ValueError("tracking 的 `-` 只能单独使用")
        if amount is not None and total is not None and amount > total:
            raise ValueError(
                f"tracking 专题 `{name}` 的金额 {amount} 大于分录金额 {total}"
            )
        items.append(TrackingSlice(name=name, amount=amount))
    names = [item.name for item in items]
    if len(set(names)) != len(names):
        raise ValueError(f"tracking 的专题名重复：{text}")
    return tuple(items)
