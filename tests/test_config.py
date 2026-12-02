"""config.yml 严格解析：重复键、行号定位、金额写法和缓存字段。"""

import textwrap
from decimal import Decimal
from pathlib import Path

import pytest

from budget_tool.config import load_config
from budget_tool.errors import InputError

MINIMAL = """\
ledger:
  path: main.bean
  cutover: '2026-03-01'
budgets: budget.yml
defaults:
  expense_category: 生活开销
report:
  currency: CNY
"""


def _write_case(tmp_path: Path, config_text: str = MINIMAL) -> Path:
    (tmp_path / "main.bean").write_text(
        'option "operating_currency" "CNY"\n', encoding="utf-8"
    )
    (tmp_path / "budget.yml").write_text(
        "periods:\n  '2026-03': {}\n", encoding="utf-8"
    )
    (tmp_path / "config.yml").write_text(
        textwrap.dedent(config_text), encoding="utf-8"
    )
    return tmp_path / "config.yml"


def test_minimal_config_loads(tmp_path: Path) -> None:
    config = load_config(_write_case(tmp_path))
    assert config.cutover.isoformat() == "2026-03-01"
    assert config.expense_category == "生活开销"
    assert config.income_purpose == "已收入资金"
    assert config.expense_purpose == "待支出资金"


def test_duplicate_key_reports_both_lines(tmp_path: Path) -> None:
    path = _write_case(
        tmp_path,
        """\
        ledger:
          path: main.bean
          cutover: '2026-03-01'
        budgets: budget.yml
        defaults:
          expense_category: 生活开销
        report:
          currency: CNY
        debug: false
        debug: true
        """,
    )

    with pytest.raises(InputError) as info:
        load_config(path)
    message = str(info.value)
    assert "重复键" in message
    assert "第 9 行" in message and "第 10 行" in message


def test_unknown_field_reports_line(tmp_path: Path) -> None:
    path = _write_case(
        tmp_path,
        MINIMAL.replace("report:\n", "typo_field: true\nreport:\n"),
    )

    with pytest.raises(InputError) as info:
        load_config(path)
    message = str(info.value)
    assert "未知配置字段" in message
    assert "config.yml:7" in message


def test_unquoted_cutover_is_error(tmp_path: Path) -> None:
    path = _write_case(
        tmp_path,
        MINIMAL.replace("cutover: '2026-03-01'", "cutover: 2026-03-01"),
    )

    with pytest.raises(InputError) as info:
        load_config(path)
    message = str(info.value)
    assert "必须用引号" in message
    assert "config.yml:3" in message


def test_opening_amount_rejects_scientific_notation(tmp_path: Path) -> None:
    path = _write_case(
        tmp_path,
        """\
        ledger:
          path: main.bean
          cutover: '2026-03-01'
          opening:
            Assets:Bank:
              CNY:
                生活费: '1e3'
        budgets: budget.yml
        defaults:
          expense_category: 生活开销
        report:
          currency: CNY
        """,
    )

    with pytest.raises(InputError) as info:
        load_config(path)
    message = str(info.value)
    assert "科学计数法" in message
    assert "config.yml:7" in message


def test_opening_amount_keeps_decimal_precision(tmp_path: Path) -> None:
    path = _write_case(
        tmp_path,
        """\
        ledger:
          path: main.bean
          cutover: '2026-03-01'
          opening:
            Assets:Bank:
              CNY:
                生活费: 1234.50
        budgets: budget.yml
        defaults:
          expense_category: 生活开销
        report:
          currency: CNY
        """,
    )

    config = load_config(path)
    assert config.opening[("Assets:Bank", "CNY", "生活费")] == Decimal("1234.50")


def test_cache_fields_are_parsed(tmp_path: Path) -> None:
    path = _write_case(
        tmp_path,
        MINIMAL
        + """\
cache:
  enabled: true
  dir: ~/.cache/beancount-budget
""",
    )

    config = load_config(path)
    assert config.cache_enabled is True
    assert str(config.cache_dir).endswith("beancount-budget")


def test_account_unknown_field_reports_line(tmp_path: Path) -> None:
    path = _write_case(
        tmp_path,
        """\
        ledger:
          path: main.bean
          cutover: '2026-03-01'
          accounts:
            Assets:Sec:
              kind: securities
              fund: 投资
              typo: true
        budgets: budget.yml
        defaults:
          expense_category: 生活开销
        report:
          currency: CNY
        """,
    )

    with pytest.raises(InputError) as info:
        load_config(path)
    message = str(info.value)
    assert "未知字段" in message
    assert "config.yml:8" in message


def test_debug_must_be_bool(tmp_path: Path) -> None:
    path = _write_case(
        tmp_path,
        MINIMAL + "debug: 'true'\n",
    )

    with pytest.raises(InputError) as info:
        load_config(path)
    assert "config.yml:9" in str(info.value)
