"""命令行入口。里程碑 1 只有 `report` 一个子命令。"""

import argparse
import json
import sys
from pathlib import Path

from .audit import certified_text, pending_text
from .engine import compute
from .errors import InputError
from .export import analysis_to_dict
from .opening import render_opening_template
from .report import render


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="budget-tool", description="Beancount 预算核对工具")
    subparsers = parser.add_subparsers(dest="command", required=True)

    report = subparsers.add_parser("report", help="输出月报或发薪周期报告")
    report.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    period = report.add_mutually_exclusive_group(required=True)
    period.add_argument("--month", help="月报月份，格式 YYYY-MM")
    period.add_argument("--cycle", help="发薪周期起点，格式 YYYY-MM-DD")

    template = subparsers.add_parser("opening-template", help="打印期初拆分模板，不写文件")
    template.add_argument("--config", required=True, type=Path, help="config.yml 路径")

    issues = subparsers.add_parser("issues", help="输出某月或某发薪周期的待审清单")
    issues.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    issues_period = issues.add_mutually_exclusive_group()
    issues_period.add_argument("--month", help="月份，格式 YYYY-MM；默认当前月")
    issues_period.add_argument("--cycle", help="发薪周期起点，格式 YYYY-MM-DD")

    compare = subparsers.add_parser("compare", help="把新工具和 v6 的月度 JSON 做对比")
    compare.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    compare.add_argument("--v6-dir", required=True, type=Path, help="v6 JSON 目录，文件名 YYYY-MM.json")
    compare.add_argument("--from", dest="from_month", required=True, help="起始月份 YYYY-MM")
    compare.add_argument("--to", dest="to_month", required=True, help="结束月份 YYYY-MM")

    export = subparsers.add_parser("export", help="导出月报或发薪周期报告的 JSON")
    export.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    export_period = export.add_mutually_exclusive_group(required=True)
    export_period.add_argument("--month", help="月报月份，格式 YYYY-MM")
    export_period.add_argument("--cycle", help="发薪周期起点，格式 YYYY-MM-DD")

    query = subparsers.add_parser("query", help="查询流水、余额等")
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

    tui = subparsers.add_parser("tui", help="打开只读终端界面；账本变化会自动重算")
    tui.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    tui.add_argument("--month", help="初始月份，格式 YYYY-MM；默认当前月")
    return parser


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
            return 0
        if args.command == "compare":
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
            return 0 if not failed else 1
        if args.command == "export":
            analysis = compute(args.config, args.month, args.cycle)
            print(json.dumps(analysis_to_dict(analysis), ensure_ascii=False, indent=2))
            return 0 if analysis.status == "certified" else 1
        if args.command == "query":
            from .query import run_flow_query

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
        if args.command == "tui":
            from .tui import current_month, run_tui

            run_tui(args.config, args.month or current_month())
            return 0
        if args.command == "issues":
            if args.month is None and args.cycle is None:
                from .tui import current_month

                args.month = current_month()
            analysis = compute(
                args.config, args.month, args.cycle, collect_all=True
            )
            print(
                pending_text(analysis)
                if analysis.status == "pending"
                else certified_text(analysis),
                end="",
            )
            return 0 if analysis.status == "certified" else 1
        analysis = compute(args.config, args.month, args.cycle)
    except InputError as error:
        print(f"配置错误：{error}", file=sys.stderr)
        return 2
    print(render(analysis), end="")
    return 0 if analysis.status == "certified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
