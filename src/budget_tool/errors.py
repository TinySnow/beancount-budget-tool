"""输入边界使用的错误类型。"""


class InputError(Exception):
    """配置文件、预算文件或账本路径本身无法读取。"""

    def __init__(self, message: str, source: str | None = None) -> None:
        self.message = message
        self.source = source
        super().__init__(f"{message}（{source}）" if source else message)


class RuleError(Exception):
    """交易本身不满足当前规则；由 compute 转成待审项。"""

    def __init__(
        self,
        code: str,
        problem: str,
        fix: str,
        after: str = "修好后重新运行",
        details: tuple[str, ...] = (),
    ) -> None:
        self.code = code
        self.problem = problem
        self.fix = fix
        self.after = after
        self.details = details
        super().__init__(problem)
