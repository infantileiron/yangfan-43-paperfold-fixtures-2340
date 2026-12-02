"""区间解析与区间运算测试。"""

import math

import pytest

from src.business.ranges import (
    Interval,
    RangeValueError,
    as_interval,
    max_band_coverage,
    parse_range_text,
)


@pytest.mark.parametrize("text,expected", [
    ("0.42~0.68", (0.42, 0.68)),
    ("0.42-0.68", (0.42, 0.68)),
    ("0.42–0.68", (0.42, 0.68)),
    ("0.42—0.68", (0.42, 0.68)),
    ("0.42～0.68", (0.42, 0.68)),
    ("[0.42, 0.68]", (0.42, 0.68)),
    ("(0.42，0.68)", (0.42, 0.68)),
    ("0.42至0.68", (0.42, 0.68)),
    ("0.42到0.68", (0.42, 0.68)),
    ("【0.42~0.68】", (0.42, 0.68)),
    ("  1.10 / 1.40 ", (1.10, 1.40)),
    ("1e-1~2e-1", (0.1, 0.2)),
])
def test_parse_range_text_syntaxes(text, expected):
    assert parse_range_text(text) == expected


def test_parse_range_rejects_bad_and_reversed():
    with pytest.raises(RangeValueError):
        parse_range_text("不是范围")
    with pytest.raises(RangeValueError):
        parse_range_text("0.8~0.2")
    with pytest.raises(RangeValueError):
        Interval(1.0, 0.0)
    with pytest.raises(RangeValueError):
        Interval(float("nan"), 1.0)


@pytest.mark.parametrize("value,lo,hi", [
    (0.5, 0.5, 0.5),
    ("0.5", 0.5, 0.5),
    ("0.3~0.8", 0.3, 0.8),
    ((0.3, 0.8), 0.3, 0.8),
    ([0.3, 0.8], 0.3, 0.8),
    ({"lo": 0.3, "hi": 0.8}, 0.3, 0.8),
    ({"low": 0.3, "high": 0.8}, 0.3, 0.8),
    (Interval(0.3, 0.8), 0.3, 0.8),
])
def test_as_interval_forms(value, lo, hi):
    interval = as_interval(value)
    assert interval.lo == lo and interval.hi == hi
    assert interval.mid == pytest.approx((lo + hi) / 2)


def test_interval_intersect_and_canonical():
    wide = Interval(0.3, 0.8)
    narrowed = wide.intersect(Interval(0.45, 0.6))
    assert (narrowed.lo, narrowed.hi) == (0.45, 0.6)
    assert wide.canonical_cell() == "0.3~0.8"
    assert Interval(0.5, 0.5).canonical_cell() == 0.5
    with pytest.raises(RangeValueError):
        wide.intersect(Interval(5.0, 6.0))


def test_max_band_coverage_counts_overlap_layers():
    # 两条容忍带在区间中段重叠，最大重叠层数为 2。
    assert max_band_coverage(0.0, 10.0, [(0.0, 4.0), (3.0, 7.0)]) == 2
    # 互不相交 -> 最大 1（每带各自覆盖）。
    assert max_band_coverage(0.0, 10.0, [(0.0, 2.0), (8.0, 10.0)]) == 1
    # 没有任何交集。
    assert max_band_coverage(0.0, 1.0, [(5.0, 6.0)]) == 0
