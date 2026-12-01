# 示例

`example_01` 是最小闭环：

- 工资进入 `自由资金`；
- 虚拟划出 `生活费`；
- 只有自然月报告。

运行：

```bash
budget-tool report --config examples/example_01/config.yml --month 2026-10
budget-tool issues --config examples/example_01/config.yml --month 2026-10
```

更完整的配置字段见 [配置参考](../docs/配置.md)。
