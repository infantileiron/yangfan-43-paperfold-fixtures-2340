"""截面量测区间（只量出范围的短单截面）。

五个截面量在 CSV 中通常是数字；当现场只量出范围时，单元格写成
``0.42~0.68``、``0.42-0.68``、``[0.42, 0.68]``、``0.42至0.68`` 等形式。
业务层统一用 :class:`Interval` 表示闭区间，点值退化为 ``[x, x]``。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

FEATURE_KEYS = ("thickness", "channel", "depth", "rebound", "offset")

# 区间文本里除小数点、科学计数法外的分隔符。
_RANGE_PATTERN = re.compile(
    r"^\s*[\[\(【｢「]?\s*"
    r"(?P<lo>[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*"
    r"(?P<sep>~|～|–|—|−|-|至|到|，|,|/|\|)"
    r"\s*(?P<hi>[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*"
    r"[\]\)】｣」]?\s*$"
)


class RangeValueError(ValueError):
    """区间口径不成立（无法解析、上下界颠倒或非有限值）。"""


@dataclass(frozen=True)
class Interval:
    """闭区间 ``[lo, hi]``；点量测为 ``lo == hi``。"""

    lo: float
    hi: float

    def __post_init__(self) -> None:
        lo, hi = float(self.lo), float(self.hi)
        if not (math.isfinite(lo) and math.isfinite(hi)):
            raise RangeValueError("截面范围必须是有限数字。")
        if lo > hi + 1e-12:
            raise RangeValueError(f"截面范围下界 {lo:g} 大于上界 {hi:g}。")
        object.__setattr__(self, "lo", lo)
        object.__setattr__(self, "hi", hi)

    @property
    def mid(self) -> float:
        return (self.lo + self.hi) / 2.0

    @property
    def width(self) -> float:
        return self.hi - self.lo

    @property
    def is_point(self) -> bool:
        return self.width <= 1e-12

    def contains(self, value: float, eps: float = 1e-9) -> bool:
        return self.lo - eps <= float(value) <= self.hi + eps

    def overlaps(self, other: "Interval", eps: float = 1e-9) -> bool:
        return self.lo <= other.hi + eps and other.lo <= self.hi + eps

    def intersect(self, other: "Interval") -> "Interval":
        """与实测收窄区间取交集；不相交时说明实测口径与登记范围矛盾。"""
        lo, hi = max(self.lo, other.lo), min(self.hi, other.hi)
        if lo > hi + 1e-9:
            raise RangeValueError(
                f"实测区间 [{other.lo:g}, {other.hi:g}] 与登记范围 "
                f"[{self.lo:g}, {self.hi:g}] 不相交，无法收窄。"
            )
        return Interval(lo, hi)

    def scaled_bounds(self, tolerance: float) -> tuple[float, float]:
        return self.lo / tolerance, self.hi / tolerance

    def canonical_cell(self) -> float | str:
        """写回 CSV/JSON 行的规范表示：点值用数字，范围用 ``lo~hi``。"""
        if self.is_point:
            return self.lo
        return f"{format(self.lo, 'g')}~{format(self.hi, 'g')}"


def parse_range_text(text: str) -> tuple[float, float]:
    """把多种常见区间写法解析为 ``(lo, hi)``。"""
    if not isinstance(text, str):
        raise RangeValueError("区间必须是文本或数字。")
    cleaned = text.strip().strip("﻿").strip()
    match = _RANGE_PATTERN.match(cleaned)
    if match is None:
        # 也许只是一个普通数字，交给调用方按点值处理；这里明确报错。
        raise RangeValueError(f"无法识别的截面范围写法：{text!r}")
    lo = float(match.group("lo"))
    hi = float(match.group("hi"))
    if lo > hi:
        raise RangeValueError(f"截面范围下界 {lo:g} 大于上界 {hi:g}。")
    return lo, hi


def as_interval(value) -> Interval:
    """把 CSV 标量、区间文本、``(lo, hi)``、字典或 :class:`Interval` 归一化。"""
    if isinstance(value, Interval):
        return value
    if isinstance(value, bool):
        raise RangeValueError("截面量不能是布尔值。")
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            raise RangeValueError("截面量必须是有限数字。")
        return Interval(number, number)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise RangeValueError("截面量不能为空。")
        try:
            return Interval(float(text), float(text))
        except ValueError:
            lo, hi = parse_range_text(text)
            return Interval(lo, hi)
    if isinstance(value, (tuple, list)):
        if len(value) != 2:
            raise RangeValueError("区间必须包含上下两个端点。")
        return Interval(float(value[0]), float(value[1]))
    if isinstance(value, dict):
        for low_key, high_key in (("lo", "hi"), ("low", "high"), ("min", "max")):
            if low_key in value and high_key in value:
                return Interval(float(value[low_key]), float(value[high_key]))
        raise RangeValueError(f"无法识别的区间字典：{value!r}")
    raise RangeValueError(f"不支持的截面量类型：{type(value).__name__}")


def row_intervals(row: dict) -> list[Interval]:
    """取一条记录五个截面量的区间（顺序与 :data:`FEATURE_KEYS` 一致）。"""
    return [as_interval(row[key]) for key in FEATURE_KEYS]


def midpoint_vector(row: dict) -> list[float]:
    """五个截面量的中点向量；仅用于消息传递分族，不用于范围判定。"""
    return [interval.mid for interval in row_intervals(row)]


def max_band_coverage(interval_lo: float, interval_hi: float,
                      bands: list[tuple[float, float]]) -> int:
    """若干容忍带在 ``[interval_lo, interval_hi]`` 内的最大重叠层数。

    用于补测项的最坏情形评估：固定某一列的实测值落在区间内任意位置时，
    仍可能同时存活的候选族数量的最大值。
    """
    events: list[tuple[float, int]] = []
    for band_lo, band_hi in bands:
        left = max(interval_lo, band_lo)
        right = min(interval_hi, band_hi)
        if left <= right + 1e-12:
            events.append((left, 1))
            events.append((right, -1))
    if not events:
        return 0
    # 同一点先加后减，保证边界处的重叠计数不被漏掉。
    events.sort(key=lambda event: (event[0], -event[1]))
    current = best = 0
    for _, delta in events:
        current += delta
        best = max(best, current)
    return best
