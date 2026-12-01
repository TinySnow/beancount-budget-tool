# beancount-budget

从 Beancount 账本核对预算用途、消费类别和可花金额，并生成预算报告。

当前阶段：**里程碑 5a（补标签，用户侧）与 6（查询，实现侧）并行**，5b 报告主体已完成。2026-01 到 2026-06 已认证；2026-07 到 09 由用户侧继续补标签。2023-08 到 2026-06 共 35 个月，与 v6 的规范化对比全部一致。已能处理期初、工资、消费、退款、多切片、资产互转、信用卡消费/还款、借入、预算外、日期键周期、限额五列、增值目标、发薪周期跨月拆行、`budget-order` 同日顺序、多资产/混合交易、流水账户申购/赎回、同日负债顺序、跨账户用途不一致的转移、非报告币种原币列示、证券买入/持有/卖出/盈亏、逆回购到期和份额拆分，以及报告的总览、本期收入/消费/流量汇总、外币分区、警告和来源下钻，还有只读 TUI、账本热更新、JSON 导出和 v6 月度对比。查询界面、报告完整化和 2026-07 到 09 的标签还没做。

## 可执行文件

GitHub Actions 会在每次 push 时构建独立可执行文件：

- `budget-tool-windows-x64`：Windows 免安装，运行 `budget-tool.exe`；
- `budget-tool-macos-arm64` / `budget-tool-macos-x64`：macOS 单文件。

Windows 示例：

```powershell
.\budget-tool.exe report --config .\config.yml --month 2026-06
.\budget-tool.exe issues --config .\config.yml --month 2026-06
.\budget-tool.exe tui --config .\config.yml --month 2026-06
```

TUI 是只读的；账本和配置仍在外部编辑，保存后自动重算。

按键：

- `p`：报告 / 待审；
- `f`：输入预算科目查当前周期流水，Esc 返回；
- `←` / `→`：报告上一分区 / 下一分区（总览、限额、增值、流量、账户、证券、警告等）；
- `[` / `]`：切换月份；
- `↑` / `↓`：滚动当前界面（待审长清单也用它滚动）；
- `c`：自然月 / 工资周期；
- `r`：重算；
- `q`：退出。

待审时也可以按 `f` 输入预算科目（如 `生活费`）查流水；查询结果显示期初、逐笔变动和期末，Esc 回到原来的待审/报告界面。工资周期模式要求 `budget.yml` 里有该月的 `YYYY-MM-DD` 周期键，并且有下一个周期键来确定截止日；否则会明确提示缺哪个键。

## 三份输入

- 账本：只读，include 和 glob 交给官方 Beancount 解析器。
- `config.yml`：账本口径 + 运行参数。`ledger` 下放账本路径、起算日、账户声明、期初拆分；另有默认用途、周期模式、报告币种。
- `budget.yml`：内容化配置。用途/类别的计划金额、周期时间线、消费上限。

程序不保存审批状态、数据库、中间账本，也不生成需要用户维护的中间文件。除用户显式要求的导出外，不写文件。

## 当前实现（里程碑 5a）

支持：

- 期初拆分和期初对账；
- 工资入账、消费、退款；
- 资产之间同账户虚拟调拨、跨账户转移、跨账户用途变更；
- 紧凑多切片标签，例如 `投资1009，生活费5299.32`；
- 默认收入用途、默认支出用途、默认消费类别、默认收入类别；
- 追踪专题的净额统计；
- 信用卡消费/还款、借入/还债分列；
- `fund: "-"` / `budget: "-"` 预算外边界和预算外余额；
- `budget.yml` 日期键切周期、上限继承、限额五列和最多可花；
- 自然月增值目标：计划净划拨、实际净划拨、差额、期末余额；
- 发薪周期报告：`--cycle YYYY-MM-DD`，跨月时 allocation 按自然月拆行；
- `budget-order` 同日顺序、同日资金链依赖排序、零金额交易；
- 多资产收入/消费、资产+收入+负债等混合交易；
- `kind: balance` / `kind: flow` 账户；流水账户只记累计申赎，可为负，不进入可花现金；
- 流水账户统一接口 `flow.handle_flow_transaction`，K-1 限制条件在模块内部；
- 同日负债增加先于负债减少，修复信用卡还款顺序问题；
- 跨账户转移允许两侧用途不同，记录到“用途不一致的资产转移”；
- 支付宝基金全部按 `kind: flow` 处理；
- 非报告币种按原币记录和列示，CNY 目标只算 CNY；
- 同币种外币消费/负债/转账、同用途 CNY ↔ 外币购汇；
- 逐月对账推进到 2026-06；2023-08 到 2026-06 共 35 个月与 v6 对比全部 ok；
- 证券买入/持有：`kind: securities`、成本、数量、手续费、按成本持仓表；
- 证券卖出：多批次成本、已实现盈亏、卖出所得按 fund 切片；
- 逆回购到期、份额拆分；银证转账复用普通资产转移；
- `budget-tool tui`：月报、待审清单、账本/配置热更新；
- `budget-tool issues`：直接输出待审文件和行号，巡检模式会继续扫完全部交易；
- `budget-tool export`：导出稳定 JSON；
- `budget-tool query flow`：按预算科目/账户查询区间流水，带期初、逐笔变动、变动后余额和账本来源；默认最新在前，`--order asc` 可正序；`--from/--to` 支持月份或精确日期；待审时也能查询，但会标明“待审诊断”；`kind: flow` 账户用 `--account` 可查累计申赎流水；
- `budget-tool compare`：把新工具和 v6 的月度 JSON 做规范化对比；
- 报告增加“本期流量”（带账本 `文件:行号` 来源）、“本期收入”、“本期消费”占比/合计、“警告”（负余额、限额超支、现金缺口、用途不一致转移）和“外币分区（原币）”；
- 多用途资产腿必须显式 fund，否则报 `FUND_SOURCE_AMBIGUOUS`；
- 特殊账户族里的新账户必须先声明，否则报 `ACCOUNT_DECLARATION_MISSING`；
- 待审余额只列非零科目；
- 完成结构重构：`legs.py`、`handlers.py`、`securities.py`、`state.py`、`allocation.py`、`diagnostics.py` 分工。

还没做：2023-07 初始化、查询界面、报告完整化。

```bash
python3.14 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/budget-tool report --config examples/example_01/config.yml --month 2026-10
.venv/bin/budget-tool report --config real/config.yml --cycle 2023-08-14
.venv/bin/budget-tool issues --config real/config.yml --month 2026-06
.venv/bin/budget-tool tui --config real/config.yml --month 2026-06
.venv/bin/budget-tool export --config real/config.yml --month 2026-06
.venv/bin/budget-tool query flow --config real/config.yml \
  --from 2026-06-01 --to 2026-06-30 --subject 生活费 --order desc
.venv/bin/budget-tool compare --config real/config.yml --v6-dir /tmp/v6-json \
  --from 2023-08 --to 2026-06
.venv/bin/pytest -q
```

## 本金保全型资产转换（可选）

逆回购、短期现金管理产品这类“现金 → 资产 → 现金”的交易，可以开启本金保全模式：买入时自动从多个用途扣款，到期按原用途退回本金，利息单独进指定用途。

```yaml
ledger:
  accounts:
    Assets:Invest-投资:证券:银河证券:人民币资产:
      kind: balance
      payable: false
      fund: 投资
      auto_draw: [投资, 额外储蓄, 留存资金贷款]
  conversions:
    - symbols: [SEC_131810, SEC_204001]
      match: [agreementNumber]
      fee_fund: 投资
      interest_fund: 投资
      start: '2026-08-01'
```

规则：

- 只对 `symbols` 里的证券生效；
- 现金腿不写 fund 时按 `auto_draw` 顺序扣本金；
- `fee_fund` 优先扣手续费；
- 买入和到期用 `match` 中的第一个可用 metadata 匹配合同；
- 到期本金原样退回，利息进 `interest_fund`；
- 匹配不到合同、扣款不足、利息不符都会待审；
- `start` 之后的交易才启用；开启时不要有跨越 `start` 的未到期合同。

```yaml
# 默认不开启；不配置 conversions 时，证券现金腿仍必须显式写 fund。
```

流水账户示例：

```yaml
ledger:
  accounts:
    Assets:Invest-投资:基金:支付宝:某基金:
      kind: flow
      fund: 投资
```

K-1 只支持同用途、等额、两腿的申购/赎回；跨用途和收益/费用等以后在 `flow` 模块内部放开。

## 设计原则

1. 用官方 `beancount` 3.2.x 做解析和 booking，不自研解析器。
2. 两条轴独立：`fund` 只出现在 Assets/Equity，`budget` 只出现在 Income/Expenses/Liabilities。
3. 规则只写一次：报告、查询、导出、终端界面都折叠同一份 `Flow`。
4. 无法唯一确定就整体待审，不猜默认值。
5. 小步迭代：每个里程碑只做声明的功能，先写用例，再写实现。

## 目录

```text
beancount-budget/
├── pyproject.toml
├── README.md
├── docs/
│   ├── 决策记录.md
│   ├── 架构概要.md
│   ├── 路线图.md
│   └── 真实账本试跑.md
├── src/budget_tool/
│   ├── 输入层：ledger.py config.py plan.py tags.py yaml_strict.py
│   ├── 规则层：legs.py flow.py periods.py
│   ├── 交易层：handlers.py securities.py
│   ├── 计算辅助：state.py allocation.py diagnostics.py
│   ├── 编排层：engine.py
│   ├── 查询层：query.py
│   ├── 呈现层：report.py audit.py export.py compare.py
│   └── 入口层：cli.py tui.py
└── tests/
```

## 文档

- [决策记录](docs/决策记录.md)
- [架构概要](docs/架构概要.md)
- [路线图](docs/路线图.md)
- [真实账本试跑](docs/真实账本试跑.md)

## 当前不做

- v6 配置迁移（项目目前只有我自己使用，迁移成本不值得）。
- 市值估值、外币折算、逐笔负债清算。
- 独立审批状态、数据库、中间账本。
- 终端内编辑配置（配置只读，修改仍靠编辑器改 YAML）。
- 现金流量表（以后再说，不纳入当前里程碑）。
