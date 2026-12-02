"""当班补测额度台账：并发不超额、重试不重复扣、快照可续用。"""

import threading

import pytest

from src.business.supplement import ShiftQuota


def test_concurrent_claims_never_exceed_capacity():
    quota = ShiftQuota(capacity=10)
    outcomes = []
    barrier = threading.Barrier(64)

    def worker(index):
        barrier.wait()
        claim = quota.claim(f"supplement:ORDER-{index:03d}", sample_id=f"O{index}")
        outcomes.append(claim.granted)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(64)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(outcomes) == 10
    assert quota.used == 10
    assert quota.remaining == 0


def test_retry_same_key_deducts_once_under_concurrency():
    quota = ShiftQuota(capacity=1)
    results = []
    barrier = threading.Barrier(32)

    def worker():
        barrier.wait()
        claim = quota.claim("supplement:CY-R02", sample_id="CY-R02", field="channel")
        results.append((claim.granted, claim.replayed))

    threads = [threading.Thread(target=worker) for _ in range(32)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # 同一幂等键的所有重试都看到原始领用结果，但只有一次真正扣减。
    assert all(granted for granted, _replayed in results)
    assert quota.used == 1
    assert sum(1 for _granted, replayed in results if not replayed) == 1
    assert sum(1 for _granted, replayed in results if replayed) == 31


def test_denied_retry_stays_denied_and_never_charged():
    quota = ShiftQuota(capacity=1)
    assert quota.claim("k1").granted is True
    first = quota.claim("k2")
    assert first.granted is False and first.replayed is False
    retry = quota.claim("k2")
    assert retry.granted is False and retry.replayed is True
    assert quota.used == 1


def test_release_returns_capacity_and_reclaim_works():
    quota = ShiftQuota(capacity=1)
    assert quota.claim("k1").granted is True
    assert quota.remaining == 0
    assert quota.release("k1") is True
    assert quota.used == 0 and quota.remaining == 1
    assert quota.claim("k1").granted is True  # 释放后同键可再次领用
    assert quota.release("missing") is False


def test_snapshot_roundtrip_preserves_claims_and_continues():
    quota = ShiftQuota(capacity=3)
    quota.claim("supplement:A", sample_id="A", field="thickness",
                detail={"field": "thickness"})
    quota.claim("supplement:B", sample_id="B", field="channel")
    assert quota.claim("supplement:C", sample_id="C", field="depth").granted is True
    assert quota.claim("supplement:D", sample_id="D", field="offset").granted is False

    snapshot = quota.snapshot()
    assert snapshot["capacity"] == 3 and snapshot["used"] == 3 and snapshot["remaining"] == 0
    restored = ShiftQuota.from_snapshot(snapshot)
    assert restored.capacity == 3 and restored.used == 3 and restored.remaining == 0
    # 重试 A 不重复扣，并带回原始选型明细。
    replay = restored.claim("supplement:A")
    assert replay.replayed is True and replay.granted is True
    assert replay.detail == {"field": "thickness"}
    assert restored.used == 3
    # 额度已满，新领用仍被拒绝。
    assert restored.claim("supplement:E").granted is False
    assert restored.used == 3


def test_invalid_capacity_and_amount():
    with pytest.raises(ValueError):
        ShiftQuota(-1)
    quota = ShiftQuota(2)
    with pytest.raises(ValueError):
        quota.claim("k", amount=0)
