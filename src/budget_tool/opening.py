"""打印期初拆分模板。

只打印，不写文件，也不替用户猜用途。
"""

from pathlib import Path

from .config import load_config
from .ledger import load_ledger


def render_opening_template(config_path: Path) -> str:
    """按起算日之前的实际余额，打印一份待填的 `opening` 骨架。"""

    config = load_config(Path(config_path))
    _transactions, actual, issues = load_ledger(
        config.ledger, config.cutover, config.cutover, config.currency
    )

    lines = [
        f"# 起算日：{config.cutover:%Y-%m-%d}",
        "# 每个账户、每个币种的用途金额合计，必须等于该账户的真实余额。",
        "# 下面只给骨架和实际余额，用途由你自己填；工具不会猜。",
        "# 把下面的 `opening:` 粘贴到 config.yml 的 `ledger:` 下面，保持两格缩进。",
        "",
    ]
    for issue in issues:
        lines.append(f"# 注意：[{issue.code}] {issue.problem}：{issue.evidence}")

    visible = [
        (account, currency, amount)
        for (account, currency), amount in sorted(actual.items())
        if amount != 0
    ]
    if not visible:
        lines.append("  opening: {}")
        return "\n".join(lines) + "\n"

    lines.append("  opening:")
    for account, currency, amount in visible:
        lines.append(f"    {account}:")
        lines.append(f"      {currency}:")
        lines.append(f"        # 实际余额 {amount}")
        lines.append("        # 用途名: '金额'")
    return "\n".join(lines) + "\n"
