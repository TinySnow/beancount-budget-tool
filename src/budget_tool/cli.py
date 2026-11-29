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

    report = subparsers.add_parser("report", help="输出一个月预算报告或待审清单")
    report.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    report.add_argument("--month", required=True, help="报告月份，格式 YYYY-MM")

    template = subparsers.add_parser("opening-template", help="打印期初拆分模板，不写文件")
    template.add_argument("--config", required=True, type=Path, help="config.yml 路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "opening-template":
            print(render_opening_template(args.config), end="")
            return 0
        analysis = compute(args.config, args.month)
    except InputError as error:
        print(f"配置错误：{error}", file=sys.stderr)
        return 2
    print(render(analysis), end="")
    return 0 if analysis.status == "certified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
