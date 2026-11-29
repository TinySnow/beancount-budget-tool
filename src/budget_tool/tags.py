"""解析分录级标签。

里程碑 1 只支持单一名目；多切片、带金额、冒号写法留到里程碑 2。
"""

_SEPARATORS = ",，|｜;；、"


def parse_subject(raw: object, field: str) -> str:
    """把标签原文解析成单一名目；不合法时抛出 ValueError。"""

    if not isinstance(raw, str):
        raise ValueError(f"{field} 必须是字符串")
    text = raw.strip()
    if not text:
        raise ValueError(f"{field} 不能为空")
    if text == "-":
        return "-"
    if any(separator in text for separator in _SEPARATORS):
        raise ValueError(f"里程碑 1 暂不支持 {field} 的多切片写法：{raw!r}")
    if ":" in text or "：" in text:
        raise ValueError(f"里程碑 1 暂不支持 {field} 带金额的写法：{raw!r}")
    if text.startswith("-") or text.endswith("-"):
        raise ValueError(f"{field} 不能以连字符开头或结尾：{raw!r}")
    return text
