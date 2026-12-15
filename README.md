<div align="center">

# beancount-budget

**把 Beancount 账本变成一份能核对、能下钻的预算报告。**

[![CI](https://github.com/TinySnow/beancount-budget-tool/actions/workflows/test.yml/badge.svg?branch=master)](https://github.com/TinySnow/beancount-budget-tool/actions/workflows/test.yml)
[![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey)](#快速开始)

[功能](#功能) · [快速开始](#快速开始) · [使用](#使用) · [配置](#配置) · [TUI](#tui) · [文档](#文档) · [开发](#开发)

</div>

---

`beancount-budget` 读取三份输入：

- 一个标准 Beancount 账本；
- 一份 `config.yml`，说明账本从哪里开始、账户怎么分类；
- 一份 `budget.yml`，写预算计划和周期。

然后输出预算月报、发薪周期报告、任意日期的区间报告和待审清单，并支持终端 TUI 和流水查询。

**账本只读。** 工具不写账本、不保存审批状态、不生成数据库或中间账本。

## 界面预览

```text
2026-07 预算报告（自然月 2026-07-01 ~ 2026-07-31，统计截止 2026-07-31，CNY）

【总览】
  用途余额合计（CNY）：...
  本期收入（CNY）：...
  本期消费（CNY）：...
  收支净额（CNY）：...
  警告：0 项

【限额目标】
  科目      计划上限  结转  本期已花  理论剩余  实际剩余  最多可花  状态
  生活开销  2000.00   71.29      ...       ...       ...       ...  达标

【增值目标（自然月）】
  用途    计划净划拨  实际净划拨  差额   期末余额  状态
  储蓄    526.22      589.12      62.90  0.09      达标

【本期流量】
  日期        类型  科目      金额     来源
  2026-07-01  消费  生活开销  10.00    .../alipay.bean:1
```

完整报告包含总览、限额、增值、流量汇总、逐笔流量、账户用途、外币、证券持仓、
已实现盈亏、流水账户、转移差异、预算外、收入、消费、追踪专题、负债、警告和默认值。

TUI 默认显示总览，按分区切换查看。

## 功能

- **双轴预算**：`fund` 管资产用途，`budget` 管收入/消费类别，`tracking` 只做专题统计；
  tracking 支持按专题写金额（如 `房租 400，水电气费 37.2`），不要求合计等于分录金额。
- **自然月与发薪周期**：两种周期共用同一套账本和计划。
- **区间总览**：按任意起止日期汇总用途变动、收入/消费、追踪专题、证券等；不套用月度限额。
- **限额目标**：计划上限、结转、本期已花、理论剩余、实际剩余、最多可花。
- **用途余额分类**：合计拆成可支付现金、不可支付资产（证券按成本）、其他。
- **增值目标**：计划净划拨、实际净划拨、差额、期末余额；余额为负单独提示“存款已花光”。
- **多账户、多切片**：一条分录可以拆成多个用途，支持默认用途和显式覆盖。
- **负债**：信用卡消费、还款、借入/还债分开统计。
- **证券**：按成本批次持仓、部分卖出、多来源资金、已实现盈亏。
- **流水账户**：基金等 `kind: flow` 账户按累计申购/赎回记录。
- **本金保全转换**：可选支持逆回购等“现金 → 资产 → 现金”的自动扣款和到期退回。
- **待审清单**：文件:行号、问题、证据、怎么改、改完预期四段式，按根因分组并给出修复计划。
- **统计口径**：收入/消费/借入/还债由 `facts.py` 按分录统一投影，任何交易形态都不会漏记；
  刷卡负债计入借入，同日借还不抵消，证券已实现收益并入收入。
- **报告警告**：用途被花成负数时按同样四段式给出可划转用途、精确划转方案、
  对增值目标的影响和可粘贴片段；超支与现金缺口单独警告。
- **查询**：流水（含基金/理财流水账户去向）、任意日期快照、跨期累计余额、用途错配、
  证券成本批次与已实现盈亏。
- **导出**：文本 / JSON / CSV 三种格式，来自同一份计算；原子写、不覆盖、逐字节稳定。
- **TUI**：只读、热更新，配置 / 待审 / 报告三种状态；待审按根因筛选、Enter 看完整建议；
  报告可按周期前后跳转、输入日期直达，支持导出。

## 快速开始

### 环境

- Python 3.12+
- Beancount 3.2.x（安装依赖时自动装好）

```bash
git clone git@github.com:TinySnow/beancount-budget-tool.git
cd beancount-budget-tool

python3.12 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

### 第一条报告

仓库自带一个最小示例：

```bash
.venv/bin/budget-tool report \
  --config examples/example_01/config.yml \
  --month 2026-10
```

待审清单：

```bash
.venv/bin/budget-tool issues \
  --config examples/example_01/config.yml \
  --month 2026-10
```

## 使用

| 命令 | 用途 |
|---|---|
| `budget-tool report --config ... --month YYYY-MM` | 自然月报告 |
| `budget-tool report --config ... --cycle YYYY-MM-DD` | 发薪周期报告 |
| `budget-tool report --config ... --from YYYY-MM --to YYYY-MM` | 区间报告（也接受完整日期） |
| `budget-tool report ... --format text / json / csv [--output PATH]` | 输出或导出报告 |
| `budget-tool report ... --pending` | 只输出待审清单（含修复建议） |
| `budget-tool issues --config ... --month YYYY-MM [--group 根因]` | 待审清单，可按根因筛选 |
| `budget-tool issues ... --format csv --output pending.csv` | 导出待审清单 |
| `budget-tool query flow --config ... --from ... --to ... --subject 生活费` | 查预算科目流水 |
| `budget-tool query flow ... --account 'Assets:...'` | 查账户流水，支持 `kind: flow` |
| `budget-tool query snapshot --config ... --date YYYY-MM-DD` | 查任意日期的预算科目分布 |
| `budget-tool query balance --config ... --subject 储蓄` | 查预算科目跨期累计余额 |
| `budget-tool query mismatches --config ... --from ... --to ...` | 查用途不一致的资产转移 |
| `budget-tool query securities --config ... --symbol SEC_159915` | 查证券成本批次与已实现盈亏 |
| `budget-tool tui --config ... --month YYYY-MM` | 打开只读 TUI |
| `budget-tool export --config ... --month YYYY-MM` | 兼容入口，等同 `report --format json` |
| `budget-tool opening-template --config ...` | 打印期初拆分模板 |

### 查流水

> 本仓库只放代码，不放账本配置。实际的 `config.yml`、`budgets.yml` 放在账本仓库的
> `budget/` 目录（例如 `/Users/snow/homelab/projects/beancount/budget/config.yml`）；
> 旧版本仓库里的 `real/` 是过期的本地配置，已经删除。

```bash
# 查 2026-07 的「生活费」流水，默认最新在前
budget-tool query flow \
  --config ../beancount/budget/config.yml \
  --from 2026-07 --to 2026-07 \
  --subject 生活费

# 正序
budget-tool query flow ... --order asc

# 查某个 flow 账户的累计申赎
budget-tool query flow \
  --config ../beancount/budget/config.yml \
  --from 2026-07 --to 2026-07 \
  --account 'Assets:Invest-投资:基金:支付宝:某基金'
```

查询结果包含期初、逐笔变动、变动后余额、摘要和 `文件:行号` 来源。
区间内账本待审时，查询会标明“待审诊断”，只用于定位问题，不作为报告数字。

### 导出

```bash
# 文本报告
budget-tool report --config config.yml --month 2026-07 --format text

# JSON，供其他程序消费
budget-tool report --config config.yml --month 2026-07 --format json --output 2026-07.json

# CSV，供表格软件打开
budget-tool report --config config.yml --month 2026-07 --format csv --output 2026-07.csv

# 待审清单（含修复建议）
budget-tool report --config config.yml --month 2026-07 --pending --format csv --output pending.csv
```

写文件规则：目标已存在直接报错、不覆盖；先写同目录临时文件再原子替换，失败不留半截文件；
UTF-8；同一输入两次导出逐字节一致。金额导出保留完整精度，不做四舍五入。

退出码：`0` 成功/已认证，`1` 待审，`2` 输入或配置错误，`3` 导出写文件失败。

## TUI

```bash
budget-tool tui --config ../beancount/budget/config.yml --month 2026-07
```

按键：

| 按键 | 作用 |
|---|---|
| `←` / `→` | 报告视图切换分区；流水结果页左右滑动表格 |
| `Shift+←` / `Shift+→` | 报告视图左右滑动宽表格 |
| `[` / `]` | 上一 / 下一周期（自然月或发薪周期） |
| `g` | 输入日期或月份直达（`YYYY-MM` / `YYYY-MM-DD`） |
| `v` | 输入区间，查看跨月/跨周期的总体情况；Esc 返回月报/周期 |
| `↑` / `↓` | 待审页选择条目；其他页面滚动 |
| `Enter` | 待审页展开 / 收起完整建议 |
| `t` | 待审页按根因筛选 |
| `p` | 报告 / 待审 |
| `s` | 配置状态（只读查看生效配置） |
| `h` | 完整按键帮助页（列出所有按键） |
| `e` | 导出当前报告或待审清单 |
| `f` | 查当前周期流水：先选预算科目，再选会计科目（0 = 不指定，保留全量） |
| `y` | 复制当前分区或整份流水查询结果（纯文本，不含边框） |
| `a` | 流水结果页重新选择会计科目；0 回到该预算科目的全部账户 |
| `o` | 切换正序 / 倒序：流水结果页按查询顺序，报告页翻转当前报告所有表格的数据行 |
| `Esc` | 关闭输入框 / 关闭详情 / 从帮助或配置返回 |
| `c` | 自然月 / 工资周期 |
| `r` | 重算 |
| `q` | 退出 |

区间视图使用 `v`，例如 `2023-07 2026-12`；它汇总任意起止日期的用途变动、收入/消费、追踪专题、证券和警告，不套用月度或发薪周期限额。

查流水按 `f` 后会先列出当前区间可查的预算科目，输入编号回车；下一步列出该科目
涉及的会计科目，`0`（或直接回车）是不指定，保留全部来源和去向。输入已列出的名称也可
作为备选；`↑/↓` 可移动高亮项。结果页按 `a` 可重新选择会计科目。

报告页按 `o` 会把所有表格的数据行正序/倒序翻转（表头、说明和警告文字不动），
`区间流量` 这类长表可以直接从最新记录看起；流水的 `o` 仍是查询层正倒序，切换时
回到顶部。

TUI 的流水表格和报告表格都不折行：保持单行、列对齐，内容过宽时用可横向滚动的
正文查看。流水视图按 `←/→` 每次横移 8 列；报告视图按 `Shift+←/→` 横移，
`←/→` 仍用于切换报告分区。表头每列居中，表身文本左对齐、金额右对齐；表头只在
本列内填充，列间保留两格空隙。

每个界面底部都有**固定按键提示栏**，按当前页面列出可用按键（并显示分区
`3/19`、待审 `2/87`、正倒序等状态）；`h` 打开完整帮助页，列出全部按键。

TUI 不启用终端鼠标上报，因此可以直接用鼠标拖选文本、Cmd+C 复制、Cmd+V 粘贴；
鼠标滚轮若被终端接管，用 `↑/↓` 滚动正文。主面板没有装饰边框，拖动选区不会带进
边框字符。流水很长时不要靠拖选整份内容，直接按 `y` 复制完整当前内容（分区或整份
流水结果，纯文本）到系统剪贴板。TUI 每秒检查配置、预算和 `.bean` 文件的 mtime；
保存后自动重算。
工资周期模式下周期未结束会显示“未结束”，不会把月底当作周期终点。

## 配置

> 配置文件放在账本仓库里（`beancount/budget/config.yml` 与 `beancount/budget/budgets.yml`），
> 和账本一起版本管理；本仓库不含任何真实账本的配置。

最小配置：

```yaml
ledger:
  path: main.bean
  cutover: '2026-01-01'

budgets: budget.yml

defaults:
  income_purpose: 自由资金
  expense_purpose: 生活费
  expense_category: 生活开销
  income_category: 自由资金

cycle:
  mode: month

report:
  currency: CNY
```

账本分录只需要在对应分录下加标签：

```beancount
2026-07-10 * "工资"
  Assets:Bank:Daily 5000 CNY
    fund: "投资1000，生活费4000"
  Income:Salary -5000 CNY

2026-07-11 * "午饭"
  Expenses:Food 30 CNY
    budget: "生活开销"
  Assets:Bank:Daily -30 CNY
    fund: "生活费"
```

`config.yml` 与 `budget.yml` 使用严格 YAML：重复键、未知字段、未加引号的日期
都会报错并定位到「文件:行号」；`budget.yml` 还支持 `include` 按年拆分。

完整字段、账户类型、期初拆分、流水账户和本金保全转换见
[配置参考](docs/配置.md)。

## 项目结构

```text
src/budget_tool/
├── engine.py           # 周期、快照、交易分发、结果组装
├── state.py            # 一次计算的可变状态
├── handlers.py         # 收入、消费、负债、转移、换汇
├── securities.py       # 证券与本金保全转换
├── legs.py             # 分录解析、用途切片、资产腿归属
├── flow.py             # kind: flow 账户
├── allocation.py       # 限额、最多可花、增值目标
├── diagnostics.py      # 待审明细、期初/账户检查
├── report.py           # 文本报告和分区
├── audit.py            # 待审四段式、根因分组、排序（CLI/TUI/导出共用）
├── query/              # 查询包：flow / snapshot / balance / mismatches / securities
│   ├── common.py       # 截止日计算与待审闸门
│   ├── flow.py         # 预算科目/账户流水
│   ├── snapshot.py     # 任意日期分布
│   ├── balance.py      # 跨期累计余额
│   ├── mismatches.py   # 用途不一致的资产转移
│   └── securities.py   # 证券成本批次与已实现盈亏
├── export.py           # 文本/JSON/CSV 导出、原子写
├── tui.py              # 只读终端界面：配置/待审/报告
├── ledger.py           # 官方 Beancount 解析适配
├── config.py           # config.yml
├── plan.py             # budget.yml（支持 include）
├── yaml_strict.py      # 严格 YAML：重复键/行号/标量原文
├── tags.py             # 标签语法
├── periods.py          # 周期与计划目标
├── model.py            # 只读数据模型
└── errors.py           # 输入/规则错误
```

依赖方向：入口层 → 应用层 → 交易/计算层 → 输入/模型层。报告、查询、导出和 TUI
共用同一套计算结果，不各写一套公式。

## 开发

```bash
.venv/bin/pytest -q
```

测试覆盖标签、期初、工资、消费、退款、负债、流水账户、证券、外币、查询、导出和 TUI；共 198 个用例。

也可以构建独立可执行文件：

```bash
.venv/bin/pyinstaller packaging/budget-tool.spec
```

GitHub Actions 会为每次 push 生成：

- `budget-tool-windows-x64`
- `budget-tool-macos-arm64`
- `budget-tool-macos-x64`

Windows 版本解压后运行整个文件夹，不要只拿走 `budget-tool.exe`。

## 文档

- [使用手册](docs/使用手册.md)
- [配置参考](docs/配置.md)
- [导出与查询](docs/导出与查询.md)
- [架构概要](docs/架构概要.md)
- [路线图](docs/路线图.md)
- [验证记录](docs/验证记录.md)
- [设计决策](docs/决策记录.md)
- [贡献指南](CONTRIBUTING.md)
- [最小示例](examples/README.md)

## 当前状态

- 新工具已独立完成 2023-08 到 2026-12 的月度认证（2026-12 为进行中的月份，
  统计截止当天）；
- 2023-08 ~ 2026-12 共 41 个月全部 `issues` 为空；
- 查询（快照/余额/错配/证券批次）、文本/JSON/CSV 导出、TUI 三状态与周期跳转已完成；
- 历史对比工具只作为回归参考，不再是认证门槛；
- 后续重点：报告警告的四段式建议、超支划转方案、TUI 分区列表与性能基准。

## 不做的事

- 不做市值估值和汇率折算；
- 不做逐笔负债清算；
- 不保存审批状态、数据库或中间账本；
- 不做账本编辑，账本和配置仍在外部维护；
- 不把预算结果当作投资建议。

## License

MIT © 2026 南国微雪
