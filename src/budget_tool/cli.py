"""命令行入口。里程碑 1 只有 `report` 一个子命令。"""

import argparse
import sys
from pathlib import Path

from .engine import compute
from .errors import InputError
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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "opening-template":
            print(render_opening_template(args.config), end="")
            return 0
        analysis = compute(args.config, args.month, args.cycle)
    except InputError as error:
        print(f"配置错误：{error}", file=sys.stderr)
        return 2
    print(render(analysis), end="")
    return 0 if analysis.status == "certified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
