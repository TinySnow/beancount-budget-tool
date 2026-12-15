"""命令行入口：报告、待审、导出、查询和只读 TUI。

退出码约定（所有子命令一致）：

- `0`：成功，且报告已认证 / 查询没有待审；
- `1`：计算或查询结果为待审（不输出任何报告数字）；
- `2`：输入错误，例如配置、账本路径、参数格式不对；
- `3`：导出写文件失败，例如目标已存在或目录不存在。

所有子命令都只是 `engine.compute` 的薄封装；报告、待审、导出、查询共用
同一份 `Analysis`，不各写一套公式。
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from .audit import certified_text, issue_group, pending_text
from .engine import compute
from .errors import InputError
from .export import ExportError, export_text
from .opening import render_opening_template
from .tui import current_month

EXIT_OK = 0
EXIT_PENDING = 1
EXIT_INPUT = 2
EXIT_EXPORT = 3


def _period_arguments(parser: argparse.ArgumentParser, *, required: bool) -> None:
    """给子命令加统一的报告区间参数。"""

    group = parser.add_mutually_exclusive_group(required=required)
    group.add_argument("--month", help="月报月份，格式 YYYY-MM")
    group.add_argument("--cycle", help="发薪周期起点，格式 YYYY-MM-DD")


def _range_arguments(parser: argparse.ArgumentParser) -> None:
    """给子命令加任意起止日期的区间报告参数。"""

    parser.add_argument(
        "--from", dest="range_from", help="区间起点，YYYY-MM 或 YYYY-MM-DD"
    )
    parser.add_argument(
        "--to", dest="range_to", help="区间终点，YYYY-MM 或 YYYY-MM-DD"
    )


def _format_arguments(parser: argparse.ArgumentParser, *, default: str) -> None:
    parser.add_argument("--format", choices=("text", "json", "csv"), default=default)
    parser.add_argument("--output", type=Path, help="导出文件路径；不写则打印到标准输出")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="budget-tool", description="Beancount 预算核对工具")
    subparsers = parser.add_subparsers(dest="command", required=True)

    report = subparsers.add_parser("report", help="输出月报、发薪周期报告、区间报告或待审清单")
    report.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    _period_arguments(report, required=False)
    _range_arguments(report)
    _format_arguments(report, default="text")
    report.add_argument(
        "--pending",
        action="store_true",
        help="只输出待审清单（含修复建议），不输出报告数字",
    )

    template = subparsers.add_parser("opening-template", help="打印期初拆分模板，不写文件")
    template.add_argument("--config", required=True, type=Path, help="config.yml 路径")

    issues = subparsers.add_parser("issues", help="输出某月、某发薪周期或某区间的待审清单")
    issues.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    _period_arguments(issues, required=False)
    _range_arguments(issues)
    _format_arguments(issues, default="text")
    issues.add_argument(
        "--group", help="只输出某个根因组（键或中文标签），用于批量修"
    )

    compare = subparsers.add_parser("compare", help="把新工具和 v6 的月度 JSON 做对比")
    compare.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    compare.add_argument("--v6-dir", required=True, type=Path, help="v6 JSON 目录，文件名 YYYY-MM.json")
    compare.add_argument("--from", dest="from_month", required=True, help="起始月份 YYYY-MM")
    compare.add_argument("--to", dest="to_month", required=True, help="结束月份 YYYY-MM")

    export = subparsers.add_parser("export", help="导出报告或待审清单（text/json/csv）")
    export.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    _period_arguments(export, required=False)
    _range_arguments(export)
    _format_arguments(export, default="json")
    export.add_argument(
        "--pending",
        action="store_true",
        help="只导出待审清单（含修复建议）",
    )

    query = subparsers.add_parser("query", help="查询流水、快照、余额、错配和证券批次")
    query_sub = query.add_subparsers(dest="query_command", required=True)

    flow = query_sub.add_parser("flow", help="按预算科目/账户查询区间流水")
    flow.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    flow.add_argument("--from", dest="from_month", required=True, help="起始 YYYY-MM 或 YYYY-MM-DD")
    flow.add_argument("--to", dest="to_month", required=True, help="结束 YYYY-MM 或 YYYY-MM-DD")
    flow.add_argument("--subject", help="预算科目（用途），例如 生活费")
    flow.add_argument("--account", help="会计科目，例如 Assets:Bank:...")
    flow.add_argument("--currency", help="币种，例如 CNY")
    flow.add_argument("--format", choices=("text", "json"), default="text")
    flow.add_argument(
        "--order", choices=("asc", "desc"), default="desc",
        help="流水排序，默认 desc（最新在前）",
    )

    snapshot = query_sub.add_parser("snapshot", help="查询任意日期的预算科目分布")
    snapshot.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    snapshot.add_argument("--date", required=True, help="统计截止日，格式 YYYY-MM-DD")
    snapshot.add_argument("--account", help="只看某个会计科目")
    snapshot.add_argument("--currency", help="只看某个币种")
    snapshot.add_argument("--format", choices=("text", "json"), default="text")

    balance = query_sub.add_parser("balance", help="查询某个预算科目的跨期累计余额")
    balance.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    balance.add_argument("--subject", required=True, help="预算科目（用途），例如 储蓄")
    balance.add_argument("--from", dest="from_month", help="起始 YYYY-MM 或 YYYY-MM-DD；默认起算日")
    balance.add_argument("--to", dest="to_month", help="结束 YYYY-MM 或 YYYY-MM-DD；默认今天")
    balance.add_argument("--format", choices=("text", "json"), default="text")

    mismatches = query_sub.add_parser(
        "mismatches", help="查询跨账户资产转移两侧预算科目不一致的记录"
    )
    mismatches.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    mismatches.add_argument("--from", dest="from_month", help="起始 YYYY-MM 或 YYYY-MM-DD")
    mismatches.add_argument("--to", dest="to_month", help="结束 YYYY-MM 或 YYYY-MM-DD")
    mismatches.add_argument("--account", help="只看涉及某个会计科目的转移")
    mismatches.add_argument("--format", choices=("text", "json"), default="text")

    securities = query_sub.add_parser(
        "securities", help="按代码、账户、成本批次查询买卖与已实现盈亏"
    )
    securities.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    securities.add_argument("--from", dest="from_month", help="起始 YYYY-MM 或 YYYY-MM-DD")
    securities.add_argument("--to", dest="to_month", help="结束 YYYY-MM 或 YYYY-MM-DD；默认今天")
    securities.add_argument("--symbol", help="证券代码，例如 SEC_159915")
    securities.add_argument("--account", help="只看某个证券账户")
    securities.add_argument("--format", choices=("text", "json"), default="text")

    tui = subparsers.add_parser("tui", help="打开只读终端界面；账本变化会自动重算")
    tui.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    tui.add_argument("--month", help="初始月份，格式 YYYY-MM；默认当前月")
    return parser


def _print_exported(text: str, path: Path | None) -> None:
    """有输出路径时只提示路径，否则把内容写到标准输出。"""

    if path is None:
        print(text, end="" if text.endswith("\n") else "\n")
    else:
        print(f"已导出：{path}")


def _compute_from_args(args: argparse.Namespace, *, collect_all: bool = False):
    """按命令行参数选择月度、发薪周期或区间计算；参数冲突立即报错。"""

    has_range = args.range_from is not None or args.range_to is not None
    has_period = args.month is not None or args.cycle is not None
    if has_range:
        if args.range_from is None or args.range_to is None:
            raise InputError("`--from` 和 `--to` 必须同时提供")
        if has_period:
            raise InputError("`--month`/`--cycle` 与 `--from`/`--to` 只能选一组")
        return compute(
            args.config,
            range_start=args.range_from,
            range_end=args.range_to,
            collect_all=collect_all,
        )
    if not has_period:
        raise InputError("必须提供 --month、--cycle 或 --from/--to")
    return compute(
        args.config, args.month, args.cycle, collect_all=collect_all
    )


def _run_report_export(args: argparse.Namespace) -> int:
    """report / export 共用的导出逻辑。"""

    analysis = _compute_from_args(args)
    if analysis.status == "pending":
        # 报告一旦待审就不输出数字；此时补一次全量巡检，尽量列出所有待审项。
        analysis = _compute_from_args(args, collect_all=True)
    if args.pending:
        # `--pending` 在任何格式下都只导出待审清单，不混入报告数字。
        text = export_text(analysis, "issues", args.format)
        if args.output is not None:
            export_text(analysis, "issues", args.format, path=args.output)
        else:
            _print_exported(text, None)
        return EXIT_OK if analysis.status == "certified" else EXIT_PENDING

    if args.format == "text":
        text = export_text(analysis, "report", "text")
        if args.output is not None:
            from .export import write_export

            write_export(text, args.output)
        else:
            print(text, end="")
    else:
        text = export_text(analysis, "report", args.format)
        if args.output is not None:
            export_text(analysis, "report", args.format, path=args.output)
        else:
            _print_exported(text, None)
    return EXIT_OK if analysis.status == "certified" else EXIT_PENDING


def _run_issues(args: argparse.Namespace) -> int:
    """`issues` 子命令：支持按根因筛选和三种导出格式。"""

    if (
        args.month is None
        and args.cycle is None
        and args.range_from is None
        and args.range_to is None
    ):
        args.month = current_month()
    analysis = _compute_from_args(args, collect_all=True)

    # `--group` 同时接受根因键（purpose/slice/...）和中文标签。
    group_key: str | None = None
    if args.group:
        wanted = args.group.strip()
        for issue in analysis.issues:
            key, label = issue_group(issue)
            if wanted in {key, label}:
                group_key = key
                break
        if group_key is None and analysis.status == "pending":
            raise InputError(f"没有这个根因组：{wanted}")

    if args.format == "text":
        if analysis.status != "pending":
            text = certified_text(analysis)
        else:
            # 文本清单保留「共 N 条」的总数，并只展示筛选后的条目。
            text = pending_text(analysis, group=group_key)
        if args.output is not None:
            from .export import write_export

            write_export(text, args.output)
        else:
            print(text, end="")
        return EXIT_OK if analysis.status == "certified" else EXIT_PENDING

    # 机器格式只导出筛选后的条目；JSON/CSV 的 total 因此是筛选后条数。
    selected = analysis
    if group_key is not None:
        issues = tuple(
            issue
            for issue in analysis.issues
            if issue_group(issue)[0] == group_key
        )
        selected = replace(analysis, issues=issues)
    if args.output is not None:
        export_text(selected, "issues", args.format, path=args.output)
    else:
        print(export_text(selected, "issues", args.format), end="")
    return EXIT_OK if selected.status == "certified" else EXIT_PENDING


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32":
        # Windows 默认 cp1252 控制台无法输出中文帮助和报告。
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        if args.command == "opening-template":
            print(render_opening_template(args.config), end="")
            return EXIT_OK
        if args.command == "compare":
            return _run_compare(args)
        if args.command in {"report", "export"}:
            return _run_report_export(args)
        if args.command == "issues":
            return _run_issues(args)
        if args.command == "query":
            return _run_query(args)
        if args.command == "tui":
            from .tui import run_tui

            run_tui(args.config, args.month or current_month())
            return EXIT_OK
        raise InputError(f"未知命令：{args.command}")
    except ExportError as error:
        print(f"导出错误：{error}", file=sys.stderr)
        return EXIT_EXPORT
    except InputError as error:
        print(f"配置错误：{error}", file=sys.stderr)
        return EXIT_INPUT


def _run_compare(args: argparse.Namespace) -> int:
    """可选的历史 JSON 回归对比；不参与日常报告。"""

    from .compare import compare_month
    from .tui import month_shift

    month = args.from_month
    results = []
    while month <= args.to_month:
        path = args.v6_dir / f"{month}.json"
        if not path.exists():
            results.append({"month": month, "status": "missing-v6", "diffs": []})
        else:
            results.append(compare_month(args.config, month, path))
        month = month_shift(month, 1)
    failed = False
    for result in results:
        status = result["status"]
        if status != "ok":
            failed = True
        print(f"{result['month']}  {status}")
        for diff in result["diffs"][:20]:
            print(
                f"  {diff['section']}: {diff['key']}  "
                f"new={diff['new']} v6={diff['v6']}"
            )
        if len(result["diffs"]) > 20:
            print(f"  ... 还有 {len(result['diffs']) - 20} 条差异")
    return EXIT_OK if not failed else EXIT_PENDING


def _run_query(args: argparse.Namespace) -> int:
    """分发 `query` 的子命令。"""

    from .query import (
        run_balance_query,
        run_flow_query,
        run_mismatches_query,
        run_securities_query,
        run_snapshot_query,
    )

    if args.query_command == "flow":
        return run_flow_query(
            args.config,
            args.from_month,
            args.to_month,
            subject=args.subject,
            account=args.account,
            currency=args.currency,
            output_format=args.format,
            order=args.order,
        )
    if args.query_command == "snapshot":
        return run_snapshot_query(
            args.config,
            args.date,
            account=args.account,
            currency=args.currency,
            output_format=args.format,
        )
    if args.query_command == "balance":
        return run_balance_query(
            args.config,
            args.subject,
            from_text=args.from_month,
            to_text=args.to_month,
            output_format=args.format,
        )
    if args.query_command == "mismatches":
        return run_mismatches_query(
            args.config,
            from_text=args.from_month,
            to_text=args.to_month,
            account=args.account,
            output_format=args.format,
        )
    if args.query_command == "securities":
        return run_securities_query(
            args.config,
            symbol=args.symbol,
            account=args.account,
            from_text=args.from_month,
            to_text=args.to_month,
            output_format=args.format,
        )
    raise InputError(f"未知查询命令：{args.query_command}")


if __name__ == "__main__":
    raise SystemExit(main())
