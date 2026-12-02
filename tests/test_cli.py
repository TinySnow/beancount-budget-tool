"""命令行入口：退出码、按根因筛选、导出与待审输出。"""

import json
import shutil
from pathlib import Path

from budget_tool import cli

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "example_01"


def _copy_example(tmp_path: Path) -> Path:
    for name in ("main.bean", "config.yml", "budget.yml"):
        shutil.copyfile(EXAMPLE / name, tmp_path / name)
    return tmp_path / "config.yml"


def _make_pending(tmp_path: Path) -> Path:
    config = _copy_example(tmp_path)
    ledger = tmp_path / "main.bean"
    source = ledger.read_text(encoding="utf-8")
    source = source.replace(
        '2026-10-08 * "雇主" "工资"\n',
        '2026-10-08 * "雇主" "工资"\n  fund: "自由资金"\n',
    )
    source = source.replace(
        '  Assets:Bank:Daily 5000 CNY\n    fund: "自由资金"\n',
        '  Assets:Bank:Daily 5000 CNY\n',
    )
    ledger.write_text(source, encoding="utf-8")
    return config


def test_certified_report_exit_code_and_header(tmp_path: Path, capsys) -> None:
    config = _copy_example(tmp_path)

    code = cli.main(["report", "--config", str(config), "--month", "2026-10"])

    output = capsys.readouterr().out
    assert code == cli.EXIT_OK
    assert "认证状态：已认证" in output
    assert "账本：" in output


def test_pending_report_exit_code_and_no_numbers(tmp_path: Path, capsys) -> None:
    config = _make_pending(tmp_path)

    code = cli.main(["report", "--config", str(config), "--month", "2026-10"])

    output = capsys.readouterr().out
    assert code == cli.EXIT_PENDING
    assert "待审清单" in output
    assert "【总览】" not in output


def test_issues_group_filter_accepts_label(tmp_path: Path, capsys) -> None:
    config = _make_pending(tmp_path)

    code = cli.main(
        [
            "issues",
            "--config",
            str(config),
            "--month",
            "2026-10",
            "--group",
            "结构：交易级标签",
        ]
    )

    output = capsys.readouterr().out
    assert code == cli.EXIT_PENDING
    assert "当前 1 条 / 共 2 条" in output
    assert "TXN_TAG" in output


def test_pending_json_export_contains_suggestions(tmp_path: Path, capsys) -> None:
    config = _make_pending(tmp_path)

    code = cli.main(
        ["report", "--config", str(config), "--month", "2026-10", "--pending", "--format", "json"]
    )

    output = capsys.readouterr().out
    assert code == cli.EXIT_PENDING
    document = json.loads(output)
    assert document["status"] == "pending"
    assert document["total"] == 2
    issue = next(item for item in document["issues"] if item["code"] == "TXN_TAG")
    assert issue["file"] and issue["line"]
    assert issue["problem"] and issue["fix"] and issue["after"]


def test_export_refuses_overwrite(tmp_path: Path, capsys) -> None:
    config = _copy_example(tmp_path)
    target = tmp_path / "report.json"

    first = cli.main(
        [
            "report", "--config", str(config), "--month", "2026-10",
            "--format", "json", "--output", str(target),
        ]
    )
    second = cli.main(
        [
            "report", "--config", str(config), "--month", "2026-10",
            "--format", "json", "--output", str(target),
        ]
    )

    captured = capsys.readouterr()
    assert first == cli.EXIT_OK
    assert target.is_file()
    assert second == cli.EXIT_EXPORT
    assert "已存在" in captured.err


def test_config_error_exit_code(tmp_path: Path, capsys) -> None:
    code = cli.main(
        ["report", "--config", str(tmp_path / "nope.yml"), "--month", "2026-10"]
    )

    captured = capsys.readouterr()
    assert code == cli.EXIT_INPUT
    assert "配置错误" in captured.err
