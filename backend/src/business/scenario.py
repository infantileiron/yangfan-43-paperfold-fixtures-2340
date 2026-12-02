"""区间补测场景的固定演示数据（不改动 2026-11-29 种子班次）。

用于单元测试与本地演示，覆盖：
* 窄范围且全范围唯一同族、同一夹具合用 -> 本班走台；
* 跨族范围 -> minimax 补测项 + 额度领用（待补测，不挡后续确定单）；
* 额度耗尽 -> 独立试压并写明缘由；
* 单族但范围宽到夹具不能全范围覆盖 -> 补测后收窄再判。
"""

from random import Random

from .profiles import FEATURES

# 与种子一致的四个机械族中心，这里只取前三族并配三套夹具。
CENTERS = ((.5, .9, .24, 12., .21), (1.14, 2.4, .53, 22., .42),
           (1.65, 3.7, .88, 34., .82))
JITTER = (.035, .07, .04, 1.2, .038)


def make_row(identifier, split, values, presses=None, priority=None,
             setup=None, due=None):
    feature_map = {}
    for key, value in zip(FEATURES, values):
        feature_map[key] = round(value, 4) if isinstance(value, (int, float)) else value
    return dict(sample_id=identifier, split=split, presses=presses,
                priority=priority, setup=setup, due=due, **feature_map)


def range_scenario_rows():
    """返回一套含区间短单的完整班次记录（36 条历史试条 + 3 夹具 + 7 短单）。"""
    generator = Random(20261202)
    rows = []
    for family, center in enumerate(CENTERS, 1):
        for i in range(12):
            values = [generator.gauss(value, spread)
                      for value, spread in zip(center, JITTER)]
            rows.append(make_row(f"CY-H{family}-{i + 1:02d}", "历史试条", values))
    for i, (center, capacity, setup) in enumerate(
            zip(CENTERS, (10, 8, 5), (4, 5, 6)), 1):
        rows.append(make_row(f"CY-F{i:02d}", "夹具", center,
                             presses=capacity, setup=setup))

    c0, c1, c2 = CENTERS
    orders = [
        # R01：厚度只量出窄范围，其余截面为点值，全范围稳稳落在 F01 允差内。
        ("CY-R01", ("0.46~0.54", c0[1], c0[2], c0[3], c0[4]),
         dict(presses=2, priority=5, due=30)),
        # R02：厚度/槽宽/深度跨 F0-F1，回弹与偏移取两族允差重叠区。
        ("CY-R02", ("0.40~1.20", "0.7~2.6", "0.30~0.50", 17.0, 0.31),
         dict(presses=2, priority=4, due=60)),
        # R03：跨 F1-F2 的对称构造。
        ("CY-R03", ("1.05~1.75", "2.0~4.0", "0.40~0.95", "18~36", "0.30~0.95"),
         dict(presses=2, priority=3, due=70)),
        # R04：另一个 F0-F1 跨族单（槽宽也为范围），用于额度耗尽场景。
        ("CY-R04", ("0.45~1.10", "0.8~2.5", "0.20~0.60", 17.0, 0.31),
         dict(presses=1, priority=2, due=90)),
        # R05：始终属 F0，但厚度范围宽到 F01 不能全范围覆盖；补测厚度后可定。
        ("CY-R05", ("0.30~0.80", c0[1], c0[2], c0[3], c0[4]),
         dict(presses=2, priority=1, due=100)),
        # R07：低优先级但可确定排产的 F2 窄范围单，验证等待单不挡时序。
        ("CY-R07", (f"{c2[0] - 0.05:.2f}~{c2[0] + 0.05:.2f}", c2[1], c2[2], c2[3], c2[4]),
         dict(presses=2, priority=1, due=120)),
        # R06：保留编号空位说明用，实际不生成（测试可单独构造反馈数据）。
    ]
    for identifier, values, options in orders:
        rows.append(make_row(identifier, "待排单", list(values), **options))
    return rows


def feedback_for(measurements):
    """把 ``[(sample_id, field, value_or_(lo,hi))]`` 转成反馈接口入参。"""
    payload = []
    for sample_id, field, reading in measurements:
        if isinstance(reading, (tuple, list)):
            payload.append(dict(sample_id=sample_id, field=field,
                                lo=float(reading[0]), hi=float(reading[1])))
        else:
            payload.append(dict(sample_id=sample_id, field=field, value=float(reading)))
    return payload
