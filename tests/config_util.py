"""测试辅助：把旧的平铺配置转成新的 ledger 分组结构。

生产代码只接受新结构；测试里保留旧写法便于逐项对照，写入前统一转换。
"""

import yaml


def new_config(text: str) -> str:
    data = yaml.safe_load(text)
    if isinstance(data.get("ledger"), dict):
        return text
    ledger = {"path": data.pop("ledger")}
    for key in ("cutover", "accounts", "opening"):
        if key in data:
            ledger[key] = data.pop(key)
    data["ledger"] = ledger
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
