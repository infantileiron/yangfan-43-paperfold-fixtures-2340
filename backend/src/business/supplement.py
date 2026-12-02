"""跨族单的补测项选择与当班补测额度台账。

规则要点（来自班次口径）：

* 跨族单最多补测一项；
* 在五个截面量中，选择“即使实测值落在当前范围最坏位置，也能排除最多
  候选族”的那一项（minimax）；
* 补测共用当班额度，并发领用在锁内完成“检查-扣减”，绝不超额；
* 领用带幂等键，同一请求重试只返回原记录，不重复扣减。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

import numpy as np

from .families import Candidate, column_worst_remaining
from .ranges import FEATURE_KEYS


@dataclass(frozen=True)
class SupplementScore:
    field: str
    label: str
    normalized_width: float
    worst_remaining: int
    worst_eliminated: int


@dataclass(frozen=True)
class SupplementChoice:
    field: str
    label: str
    scores: list[SupplementScore]
    candidate_count: int
    worst_remaining: int

    def as_dict(self) -> dict:
        return {
            "field": self.field,
            "label": self.label,
            "candidate_count": self.candidate_count,
            "worst_remaining": self.worst_remaining,
            "worst_elimination": self.candidate_count - self.worst_remaining,
            "scores": [score.__dict__ for score in self.scores],
        }


def feature_labels(profile_columns: list[dict] | None = None) -> dict[str, str]:
    if profile_columns is None:
        try:
            from .profile import PROFILE

            profile_columns = PROFILE["columns"]
        except Exception:  # pragma: no cover - 配置缺失时退化为键名
            profile_columns = []
    return {column["key"]: column.get("label", column["key"])
            for column in profile_columns if column.get("key") in FEATURE_KEYS}


def choose_supplement_item(box_lo: np.ndarray, box_hi: np.ndarray,
                           candidates: list[Candidate],
                           labels: dict[str, str] | None = None) -> SupplementChoice:
    """挑选最坏情况下排除候选族最多的补测截面项。

    对每一列 ``k`` 计算 :func:`column_worst_remaining`：补测该列得到精确值后，
    最坏情形下仍有多少候选族存活。优先取 ``worst_remaining`` 最小的列；
    并列时取当前标准化区间更宽（信息量更大）的列，再并列按五列固定顺序。
    """
    if not candidates:
        raise ValueError("没有候选族时无需选择补测项。")
    labels = labels or feature_labels()
    scores: list[SupplementScore] = []
    for index, key in enumerate(FEATURE_KEYS):
        worst_remaining = column_worst_remaining(box_lo, box_hi, candidates, index)
        scores.append(SupplementScore(
            field=key,
            label=labels.get(key, key),
            normalized_width=float(box_hi[index] - box_lo[index]),
            worst_remaining=int(worst_remaining),
            worst_eliminated=len(candidates) - int(worst_remaining),
        ))
    ranked = sorted(
        scores,
        key=lambda score: (score.worst_remaining, -score.normalized_width,
                           FEATURE_KEYS.index(score.field)),
    )
    winner = ranked[0]
    return SupplementChoice(
        field=winner.field,
        label=winner.label,
        scores=scores,
        candidate_count=len(candidates),
        worst_remaining=winner.worst_remaining,
    )


@dataclass
class QuotaClaim:
    key: str
    sample_id: str | None
    field: str | None
    amount: int
    granted: bool
    replayed: bool = False
    detail: dict | None = None


class ShiftQuota:
    """当班补测额度的线程安全台账。

    每个幂等键（通常是 ``supplement:<sample_id>``）只扣减一次；
    并发 ``claim`` 由同一把锁串行化，保证 ``used <= capacity``。
    """

    def __init__(self, capacity: int):
        capacity = int(capacity)
        if capacity < 0:
            raise ValueError("补测额度不能为负。")
        self.capacity = capacity
        self._used = 0
        self._claims: dict[str, QuotaClaim] = {}
        self._lock = threading.RLock()

    @property
    def used(self) -> int:
        with self._lock:
            return self._used

    @property
    def remaining(self) -> int:
        with self._lock:
            return self.capacity - self._used

    def get(self, key: str) -> QuotaClaim | None:
        with self._lock:
            claim = self._claims.get(key)
            if claim is None:
                return None
            return QuotaClaim(key=claim.key, sample_id=claim.sample_id, field=claim.field,
                              amount=claim.amount, granted=claim.granted,
                              replayed=False, detail=claim.detail)

    def claim(self, key: str, amount: int = 1, *,
              sample_id: str | None = None, field: str | None = None,
              detail: dict | None = None) -> QuotaClaim:
        if amount <= 0:
            raise ValueError("每次领用数量至少为 1。")
        with self._lock:
            existing = self._claims.get(key)
            if existing is not None:
                # 重试：返回原结果，绝不重复扣减。
                return QuotaClaim(
                    key=existing.key, sample_id=existing.sample_id, field=existing.field,
                    amount=existing.amount, granted=existing.granted, replayed=True,
                    detail=existing.detail,
                )
            granted = self._used + amount <= self.capacity
            if granted:
                self._used += amount
            record = QuotaClaim(key=key, sample_id=sample_id, field=field,
                                amount=amount, granted=granted, replayed=False, detail=detail)
            self._claims[key] = record
            return QuotaClaim(
                key=record.key, sample_id=record.sample_id, field=record.field,
                amount=record.amount, granted=record.granted, replayed=False,
                detail=record.detail,
            )

    def has_claim(self, key: str) -> bool:
        with self._lock:
            return key in self._claims

    def claimed_sample_ids(self) -> set[str]:
        with self._lock:
            return {claim.sample_id for claim in self._claims.values()
                    if claim.sample_id and claim.granted}

    def release(self, key: str) -> bool:
        """撤销一笔已授予的领用并归还额度（幂等）。"""
        with self._lock:
            record = self._claims.pop(key, None)
            if record is None or not record.granted:
                return False
            self._used -= record.amount
            return True

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "capacity": self.capacity,
                "used": self._used,
                "remaining": self.capacity - self._used,
                "claims": [
                    {
                        "key": claim.key,
                        "sample_id": claim.sample_id,
                        "field": claim.field,
                        "amount": claim.amount,
                        "granted": claim.granted,
                        "detail": claim.detail,
                    }
                    for claim in self._claims.values()
                ],
            }

    @classmethod
    def from_snapshot(cls, snapshot: dict | None) -> "ShiftQuota":
        quota = cls(int((snapshot or {}).get("capacity", 0)))
        if not snapshot:
            return quota
        with quota._lock:
            quota._used = int(snapshot.get("used", 0))
            for item in snapshot.get("claims", []):
                quota._claims[item["key"]] = QuotaClaim(
                    key=item["key"],
                    sample_id=item.get("sample_id"),
                    field=item.get("field"),
                    amount=int(item.get("amount", 1)),
                    granted=bool(item.get("granted")),
                    detail=item.get("detail"),
                )
        return quota
