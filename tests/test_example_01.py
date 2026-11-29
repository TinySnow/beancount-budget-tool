"""里程碑 1 的端到端验收：例 1 的工资与生活费划分。"""

import shutil
from decimal import Decimal
from pathlib import Path

from budget_tool.engine import compute

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "example_01"


def _copy_example(destination: Path) -> Path:
    for name in ("main.bean", "config.yml", "budget.yml"):
        shutil.copyfile(EXAMPLE / name, destination / name)
    return destination / "config.yml"


def test_example_01_certified(tmp_path: Path) -> None:
    config = _copy_example(tmp_path)

    analysis = compute(config, "2026-10")

    assert analysis.status == "certified"
    balances = {(row.account, row.subject): row.amount for row in analysis.balances}
    assert balances == {
        ("Assets:Bank:Daily", "自由资金"): Decimal("3000"),
        ("Assets:Bank:Daily", "生活费"): Decimal("2000"),
    }
    assert analysis.income_default == Decimal("5000")


def test_transaction_level_fund_is_pending(tmp_path: Path) -> None:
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

    analysis = compute(config, "2026-10")

    assert analysis.status == "pending"
    assert analysis.balances == ()
    assert analysis.issues
    assert analysis.issues[0].code == "TXN_TAG"
