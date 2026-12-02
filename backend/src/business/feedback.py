"""实测回传：把补测结果收窄到对应截面区间后再判。"""

from __future__ import annotations

from .ranges import FEATURE_KEYS, Interval, as_interval


def normalize_measurement(measurement: dict) -> tuple[str, Interval]:
    """把一条实测回传归一化为 ``(字段名, 新区间)``。

    支持 ``{"field": "thickness", "value": 0.62}``（精确值）或
    ``{"field": "channel", "lo": 1.1, "hi": 1.4}``（更窄范围）。
    """
    field_name = measurement.get("field")
    if field_name not in FEATURE_KEYS:
        raise ValueError(f"补测截面必须是五列之一：{', '.join(FEATURE_KEYS)}。")
    if measurement.get("value") is not None:
        value = float(measurement["value"])
        return field_name, Interval(value, value)
    if measurement.get("lo") is not None or measurement.get("hi") is not None:
        lo = float(measurement.get("lo")) if measurement.get("lo") is not None else None
        hi = float(measurement.get("hi")) if measurement.get("hi") is not None else None
        if lo is None or hi is None:
            raise ValueError(f"{field_name} 的区间回传必须同时给出 lo 与 hi。")
        return field_name, Interval(lo, hi)
    raise ValueError(f"{field_name} 的实测回传需要 value 或 lo/hi。")


def apply_measurements(rows: list[dict], measurements: list[dict]) -> list[dict]:
    """返回应用实测收窄后的新行列表（不修改入参行）。

    每条回传与该单原登记区间取交集；回传单号必须存在且属于待排单。
    """
    if not measurements:
        raise ValueError("没有收到实测回传。")
    by_id = {str(row["sample_id"]): row for row in rows}
    updates: dict[str, dict[str, Interval]] = {}
    for measurement in measurements:
        sample_id = str(measurement.get("sample_id") or "")
        row = by_id.get(sample_id)
        if row is None:
            raise ValueError(f"实测回传的记录编号 {sample_id} 不在本次数据中。")
        if row.get("split") != "待排单":
            raise ValueError(f"{sample_id} 不是待排单，不能回传短单截面实测。")
        field_name, measured = normalize_measurement(measurement)
        current = as_interval(row[field_name])
        narrowed = current.intersect(measured)
        updates.setdefault(sample_id, {})[field_name] = narrowed

    new_rows: list[dict] = []
    for row in rows:
        changes = updates.get(str(row["sample_id"]))
        if not changes:
            new_rows.append(dict(row))
            continue
        copied = dict(row)
        for field_name, interval in changes.items():
            copied[field_name] = interval.canonical_cell()
        new_rows.append(copied)
    return new_rows
