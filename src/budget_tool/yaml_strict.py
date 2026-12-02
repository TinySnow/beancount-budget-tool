"""严格 YAML 读取：重复键报错，并记录每个键的行号与标量原文。

`config.yml` 和 `budget.yml` 共用这一层：

- 重复键直接报错，不按 PyYAML 默认行为悄悄保留最后一个；
- 每个键都能定位到「文件:行号」，供语义校验给出可执行的错误；
- 保留标量原文，金额可以按用户写的十进制字面量精确解析，不经过二进制浮点。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from .errors import InputError
from .model import Source


@dataclass(frozen=True)
class YamlDocument:
    """一个已解析的 YAML 文件，带键路径索引。"""

    path: Path
    data: dict
    lines: dict[tuple[str, ...], int]
    raws: dict[tuple[str, ...], str]

    def at(self, *keys: str) -> Source:
        """返回某个键路径对应位置；找不到行号时退化为文件本身。"""

        return Source(str(self.path), self.lines.get(tuple(keys), 0))

    def raw(self, *keys: str) -> str | None:
        """返回某个标量的原文（引号已去掉、转义已解码）。"""

        return self.raws.get(tuple(keys))


def _line_hint(error: yaml.YAMLError) -> str:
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
    """遍历 YAML 节点树，记录行号和标量原文，并检测重复键。"""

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


def load_mapping(path: Path) -> YamlDocument:
    """读取一个顶层为映射的严格 YAML 文件。"""

    path = Path(path).resolve()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"无法读取 YAML 文件：{exc}", str(path)) from exc
    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        hint = _line_hint(exc)
        raise InputError(
            f"YAML 解析失败{f'（{hint}）' if hint else ''}：{exc}", str(path)
        ) from exc
    if node is None:
        raise InputError("YAML 文件是空的", str(path))
    if not isinstance(data, dict):
        raise InputError("顶层必须是映射", str(path))
    lines: dict[tuple[str, ...], int] = {}
    raws: dict[tuple[str, ...], str] = {}
    _walk_node(node, (), lines, raws, path)
    return YamlDocument(path=path, data=data, lines=lines, raws=raws)
