"""以真实历史试条为代表的族模型与全范围同族判定。

聚类仍由 :func:`src.business.clustering.cluster` 的 Affinity Propagation
消息传递完成；这里把历史试条聚出的真实代表包装成族，并提供：

* :func:`candidate_families` —— 按代表的逐列机械允差带找全区间可能落入的族；
* :func:`stable_family` —— 区间内任意一点的最近族代表都唯一不变（始终同族）；
* :func:`fixture_covers_range` —— 同一夹具在整个区间上逐列满足允差。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .profiles import TOLERANCE
from .ranges import FEATURE_KEYS, Interval, max_band_coverage

TOL_RADIUS = 1.0
EPS = 1e-9


@dataclass(frozen=True)
class Family:
    """一个由真实试条代表的族。"""

    key: str
    exemplar_id: str
    vector: np.ndarray  # 按 TOLERANCE 标准化后的代表向量

    @property
    def raw_vector(self) -> tuple[float, ...]:
        return tuple(float(value * tol) for value, tol in zip(self.vector, TOLERANCE))


@dataclass(frozen=True)
class Candidate:
    family: Family
    box_distance_sq: float


def build_history_families(rows: list[dict], features: np.ndarray,
                           history_indices: list[int], hist_representatives: np.ndarray) -> list[Family]:
    """根据历史试条上的 AP 代表构造族列表（代表均为真实试条）。"""
    families: dict[int, Family] = {}
    for local_rep in sorted({int(rep) for rep in hist_representatives}):
        global_index = history_indices[local_rep]
        row = rows[global_index]
        families[global_index] = Family(
            key=f"history:{row['sample_id']}",
            exemplar_id=str(row["sample_id"]),
            vector=np.asarray(features[global_index], dtype=float),
        )
    # 按代表编号排序，保证同一输入下结果稳定。
    return [families[index] for index in sorted(families)]


def assign_fixture_families(rows: list[dict], features: np.ndarray,
                            stock_indices: list[int], families: list[Family]) -> dict[int, str]:
    """把夹具按标准化平方距离归到最近的历史族代表。"""
    mapping: dict[int, str] = {}
    for index in stock_indices:
        point = np.asarray(features[index], dtype=float)
        nearest = min(families, key=lambda family: float(np.sum((point - family.vector) ** 2)))
        mapping[index] = nearest.key
    return mapping


def scaled_box(intervals: list[Interval]) -> tuple[np.ndarray, np.ndarray]:
    lo = np.array([interval.lo / tol for interval, tol in zip(intervals, TOLERANCE)], dtype=float)
    hi = np.array([interval.hi / tol for interval, tol in zip(intervals, TOLERANCE)], dtype=float)
    return lo, hi


def candidate_families(box_lo: np.ndarray, box_hi: np.ndarray,
                       families: list[Family]) -> list[Candidate]:
    """找全“区间与代表的逐列允差带相交”的所有候选族。

    标准化后每列允差半径为 1：族代表 ``v_k`` 的允差带是 ``[v_k-1, v_k+1]``。
    区间盒与该带在每一列都相交，才说明该族在机械允差意义上有可能。
    """
    candidates: list[Candidate] = []
    for family in families:
        reachable = True
        distance_sq = 0.0
        for k in range(len(FEATURE_KEYS)):
            band_lo = family.vector[k] - TOL_RADIUS
            band_hi = family.vector[k] + TOL_RADIUS
            if box_hi[k] < band_lo - EPS or box_lo[k] > band_hi + EPS:
                reachable = False
                break
            distance_sq += max(box_lo[k] - family.vector[k], 0.0,
                               family.vector[k] - box_hi[k]) ** 2
        if reachable:
            candidates.append(Candidate(family=family, box_distance_sq=float(distance_sq)))
    candidates.sort(key=lambda candidate: (candidate.box_distance_sq, candidate.family.key))
    return candidates


def stable_family(box_lo: np.ndarray, box_hi: np.ndarray,
                  families: list[Family]) -> Family | None:
    """返回在整个区间盒内始终为最近代表的族；不存在唯一稳定族时返回 ``None``。

    对固定族 ``f`` 与竞争族 ``g``，距离平方差
    ``d²(x,g) - d²(x,f)`` 关于每个 ``x_k`` 是线性的，其在区间上的最小值
    必在某个端点取得。若对所有竞争族该最小值都非负，则 ``f`` 在整个范围内
    都是最近族代表。
    """
    stable: list[Family] = []
    for family in families:
        if all(_nearest_everywhere(family, rival, box_lo, box_hi)
               for rival in families if rival.key != family.key):
            stable.append(family)
    return stable[0] if len(stable) == 1 else None


def _nearest_everywhere(family: Family, rival: Family,
                        box_lo: np.ndarray, box_hi: np.ndarray) -> bool:
    minimum_gap = 0.0  # min_x (d²(x, rival) - d²(x, family))
    for k in range(len(FEATURE_KEYS)):
        coeff = 2.0 * (family.vector[k] - rival.vector[k])
        constant = float(rival.vector[k] ** 2 - family.vector[k] ** 2)
        endpoint = box_lo[k] if coeff >= 0.0 else box_hi[k]
        minimum_gap += coeff * endpoint + constant
    return minimum_gap >= -1e-7


def fixture_covers_range(intervals: list[Interval], fixture_row: dict,
                         tolerance: np.ndarray = TOLERANCE) -> tuple[bool, float]:
    """同一夹具是否在整个区间上对五个截面逐列满足允差。

    返回 ``(是否覆盖, 全范围最大标准化偏差)``。
    """
    worst = 0.0
    for k, key in enumerate(FEATURE_KEYS):
        fixture_value = float(fixture_row[key])
        deviation = max(abs(intervals[k].lo - fixture_value),
                        abs(intervals[k].hi - fixture_value)) / float(tolerance[k])
        worst = max(worst, deviation)
        if deviation > TOL_RADIUS + 1e-9:
            return False, worst
    return True, worst


def column_worst_remaining(box_lo: np.ndarray, box_hi: np.ndarray,
                           candidates: list[Candidate], column: int) -> int:
    """补测第 ``column`` 列后，最坏情况下仍存活的候选族数量。

    实测值 ``x`` 落在当前区间内；某候选族在该列仍可能成立当且仅当
    ``x`` 位于其允差带内。最坏存活数即这些允差带在区间上的最大重叠层数。
    """
    bands = [(candidate.family.vector[column] - TOL_RADIUS,
              candidate.family.vector[column] + TOL_RADIUS)
             for candidate in candidates]
    return max_band_coverage(float(box_lo[column]), float(box_hi[column]), bands)
