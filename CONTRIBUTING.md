# 贡献

欢迎提交 issue 和 pull request。

## 开发

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q
```

## 原则

- 先写测试，再改规则；
- 报告、查询、导出和 TUI 共用同一套计算；
- 无法唯一确定时待审，不猜默认值；
- 不提交真实账本、账户号、金额或任何个人财务数据；
- 新增规则时同步更新 `docs/配置.md` 和 `docs/决策记录.md`。

## Pull Request

请说明：

1. 解决什么问题；
2. 对应哪个待审或报告场景；
3. 新增/修改了哪些测试；
4. 是否影响已有口径。
