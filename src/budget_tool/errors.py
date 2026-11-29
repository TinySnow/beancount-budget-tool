"""输入边界使用的错误类型。"""


class InputError(Exception):
    """配置文件、预算文件或账本路径本身无法读取。"""

    def __init__(self, message: str, source: str | None = None) -> None:
        self.message = message
        self.source = source
        super().__init__(f"{message}（{source}）" if source else message)
