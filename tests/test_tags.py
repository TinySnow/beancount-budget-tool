"""标签解析的单元测试。"""

from decimal import Decimal

import pytest

from budget_tool.tags import parse_tag, parse_tracking


def test_compact_multi_slice() -> None:
    slices = parse_tag("投资1009，生活费5299.32", "fund", Decimal("6308.32"))
    assert [(item.name, item.amount) for item in slices] == [
        ("投资", Decimal("1009")),
        ("生活费", Decimal("5299.32")),
    ]


def test_colon_and_yuan_suffix() -> None:
    slices = parse_tag("Other Usage:100|保险 400 元", "fund", Decimal("500"))
    assert [(item.name, item.amount) for item in slices] == [
        ("Other Usage", Decimal("100")),
        ("保险", Decimal("400")),
    ]


def test_bare_single_name_uses_full_amount() -> None:
    assert [(item.name, item.amount) for item in parse_tag("自由资金", "fund", Decimal("700"))] == [
        ("自由资金", Decimal("700")),
    ]


def test_duplicate_names_are_merged() -> None:
    assert [(item.name, item.amount) for item in parse_tag("投资1260，投资1009", "fund", Decimal("2269"))] == [
        ("投资", Decimal("2269")),
    ]


def test_slice_total_must_match() -> None:
    with pytest.raises(ValueError, match="切片合计"):
        parse_tag("储蓄100，电子产品200", "fund", Decimal("400"))


def test_tracking_rejects_amounts() -> None:
    assert parse_tracking("九月旅行，大额支出") == ("九月旅行", "大额支出")
    with pytest.raises(ValueError, match="不接受金额"):
        parse_tracking("旅行:100")
