"""budget.yml 解析：include 合并、重复键、金额写法和行号定位。"""

import textwrap
from decimal import Decimal
from pathlib import Path

import pytest

from budget_tool.errors import InputError
from budget_tool.plan import load_plan


def _write(path: Path, text: str) -> Path:
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def test_include_merges_rules_and_purposes(tmp_path: Path) -> None:
    _write(
        tmp_path / "budget-2026.yml",
        """\
        purposes:
          - 储蓄
        periods:
          '2026-03-07':
            expense_targets:
              生活开销: '1200'
        """,
    )
    main = _write(
        tmp_path / "budget.yml",
        """\
        include:
          - budget-2026.yml
        purposes:
          - 旅游
        periods:
          '2026-04':
            allocation_targets:
              旅游: 100
        """,
    )

    plan = load_plan(main)

    assert plan.path == main.resolve()
    assert plan.purposes == ("储蓄", "旅游")
    assert [rule.key for rule in plan.rules] == ["2026-03-07", "2026-04"]
    assert plan.rules[0].source is not None
    assert plan.rules[0].source.file.endswith("budget-2026.yml")


def test_duplicate_key_across_files_is_error(tmp_path: Path) -> None:
    _write(
        tmp_path / "child.yml",
        """\
        periods:
          '2026-03-07':
            expense_targets:
              生活开销: '1200'
        """,
    )
    main = _write(
        tmp_path / "budget.yml",
        """\
        include: child.yml
        periods:
          '2026-03-07':
            expense_targets:
              生活开销: '1300'
        """,
    )

    with pytest.raises(InputError) as info:
        load_plan(main)
    message = str(info.value)
    assert "重复定义" in message
    assert "2026-03-07" in message
    assert "child.yml" in message and "budget.yml" in message


def test_duplicate_key_in_same_file_reports_lines(tmp_path: Path) -> None:
    main = _write(
        tmp_path / "budget.yml",
        """\
        periods:
          '2026-03': {}
          '2026-03': {}
        """,
    )

    with pytest.raises(InputError) as info:
        load_plan(main)
    message = str(info.value)
    assert "重复键" in message
    assert "第 2 行" in message and "第 3 行" in message


def test_month_key_cannot_have_expense_targets(tmp_path: Path) -> None:
    main = _write(
        tmp_path / "budget.yml",
        """\
        periods:
          '2026-04':
            allocation_targets:
              储蓄: 500
            expense_targets:
              生活开销: 1200
        """,
    )

    with pytest.raises(InputError) as info:
        load_plan(main)
    message = str(info.value)
    assert "月份键" in message
    assert "expense_targets" in message
    assert "budget.yml:" in message


def test_amount_forms_and_precision(tmp_path: Path) -> None:
    main = _write(
        tmp_path / "budget.yml",
        """\
        periods:
          '2026-03':
            allocation_targets:
              储蓄: 200
              旅游: '200.50'
              基金: 200.50
              保险: null
              投资: not_assessed
        """,
    )

    plan = load_plan(main)
    targets = plan.rules[0].allocation
    assert targets["储蓄"].amount == Decimal("200")
    assert targets["旅游"].amount == Decimal("200.50")
    # 未加引号的十进制字面量也要按原文精确解析，而不是二进制浮点。
    assert targets["基金"].amount == Decimal("200.50")
    assert targets["保险"].kind == "null"
    assert targets["投资"].kind == "not_assessed"


@pytest.mark.parametrize(
    "value",
    ["'1e3'", "'-1'", "'1,000'", "'abc'", "'1+2'"],
)
def test_invalid_amounts_are_errors(tmp_path: Path, value: str) -> None:
    main = _write(
        tmp_path / "budget.yml",
        f"""\
        periods:
          '2026-03':
            allocation_targets:
              储蓄: {value}
        """,
    )

    with pytest.raises(InputError) as info:
        load_plan(main)
    assert "budget.yml:" in str(info.value)


def test_unquoted_period_key_is_error(tmp_path: Path) -> None:
    main = _write(
        tmp_path / "budget.yml",
        """\
        periods:
          2026-03-07:
            expense_targets:
              生活开销: 1200
        """,
    )

    with pytest.raises(InputError) as info:
        load_plan(main)
    assert "加引号" in str(info.value)


def test_unknown_field_reports_line(tmp_path: Path) -> None:
    main = _write(
        tmp_path / "budget.yml",
        """\
        purposes:
          - 储蓄
        typo_field: true
        periods:
          '2026-03': {}
        """,
    )

    with pytest.raises(InputError) as info:
        load_plan(main)
    message = str(info.value)
    assert "未知字段" in message
    assert "budget.yml:3" in message


def test_include_cycle_is_error(tmp_path: Path) -> None:
    _write(
        tmp_path / "a.yml",
        """\
        include: b.yml
        """,
    )
    _write(
        tmp_path / "b.yml",
        """\
        include: a.yml
        """,
    )

    with pytest.raises(InputError) as info:
        load_plan(tmp_path / "a.yml")
    assert "循环" in str(info.value)


def test_missing_include_file_is_error(tmp_path: Path) -> None:
    main = _write(
        tmp_path / "budget.yml",
        """\
        include: nope.yml
        periods:
          '2026-03': {}
        """,
    )

    with pytest.raises(InputError) as info:
        load_plan(main)
    assert "不存在" in str(info.value)
