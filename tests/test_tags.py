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


def test_tracking_names_default_to_no_amount() -> None:
    items = parse_tracking("九月旅行，大额支出")
    assert [(item.name, item.amount) for item in items] == [
        ("九月旅行", None),
        ("大额支出", None),
    ]


def test_tracking_supports_partial_amounts() -> None:
    items = parse_tracking("房租400，水电气费:37.2|其他 10 元；零 0", Decimal("437.2"))
    assert [(item.name, item.amount) for item in items] == [
        ("房租", Decimal("400")),
        ("水电气费", Decimal("37.2")),
        ("其他", Decimal("10")),
        ("零", Decimal("0")),
    ]


def test_tracking_amount_cannot_exceed_posting_total() -> None:
    with pytest.raises(ValueError, match="大于分录金额"):
        parse_tracking("房租 500", Decimal("437.2"))


def test_tracking_amounts_may_overlap_and_exceed_total_sum() -> None:
    items = parse_tracking("房租 400，水电气费 400", Decimal("437.2"))
    assert sum((item.amount for item in items), Decimal("0")) == Decimal("800")


def test_tracking_duplicate_names_are_rejected() -> None:
    with pytest.raises(ValueError, match="专题名重复"):
        parse_tracking("房租 100，房租 200", Decimal("437.2"))
