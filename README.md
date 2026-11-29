# beancount-budget

从 Beancount 账本核对预算用途、消费类别和可花金额，并生成预算报告与现金流量表。

当前阶段：**里程碑 0**。仓库里只有决策、架构概要和路线图，还没有业务代码。

## 三份输入

- 账本：只读，include 和 glob 交给官方 Beancount 解析器。
- `config.yml`：结构化配置。账本路径、起算日、默认收入/支出用途、账户覆盖、期初拆分、周期模式、报告币种。
- `budget.yml`：内容化配置。用途/类别的计划金额、周期时间线、消费上限。

程序不保存审批状态、数据库、中间账本，也不生成需要用户维护的中间文件。除用户显式要求的导出外，不写文件。

## 设计原则

1. 用官方 `beancount` 3.2.x 做解析和 booking，不自研解析器。
2. 两条轴独立：`fund` 只出现在 Assets/Equity，`budget` 只出现在 Income/Expenses/Liabilities。
3. 规则只写一次：报告、查询、导出、终端界面都折叠同一份 `Flow`。
4. 无法唯一确定就整体待审，不猜默认值。
5. 小步迭代：每个里程碑只做声明的功能，先写用例，再写实现。

## 目录（计划）

```text
beancount-budget/
├── pyproject.toml
├── README.md
├── docs/
│   ├── 决策记录.md
│   ├── 架构概要.md
│   └── 路线图.md
├── src/budget_tool/
│   ├── 输入层：config.py plan.py tags.py ledger.py yaml_strict.py
│   ├── 规则层：resolve.py book.py securities.py periods.py cashflow.py
│   ├── 投影层：report.py query.py suggest.py
│   ├── 编排层：engine.py
│   └── 入口层：cli.py tui/
└── tests/
```

## 文档

- [决策记录](docs/决策记录.md)
- [架构概要](docs/架构概要.md)
- [路线图](docs/路线图.md)

## 当前不做

- v6 配置迁移（项目目前只有我自己使用，迁移成本不值得）。
- 市值估值、外币折算、逐笔负债清算。
- 独立审批状态、数据库、中间账本。
- 终端内编辑配置（配置只读，修改仍靠编辑器改 YAML）。
