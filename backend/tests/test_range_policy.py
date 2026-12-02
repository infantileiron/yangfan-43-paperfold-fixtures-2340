"""端到端业务策略测试：种子锁定断言、区间分族、minimax 补测、额度联动、交接缘由、CSV 往返。"""

import json

import numpy as np
import pytest

from src.business.algorithm import analyze
from src.business.demo import demo_rows
from src.business.families import Candidate, candidate_families, stable_family
from src.business.feedback import apply_measurements
from src.business.handoff import project_handoff
from src.business.profile import PROFILE
from src.business.scenario import range_scenario_rows
from src.business.supplement import ShiftQuota, choose_supplement_item
from src.utils.csv_data import parse_csv, render_csv

LOCKED = {
    "CY-P01": ("CY-F01", 14, "本班走台"),
    "CY-P02": ("CY-F01", 22, "本班走台"),
    "CY-P03": (None, None, "压次不足"),
    "CY-P04": ("CY-F02", 39, "本班走台"),
    "CY-P05": (None, None, "独立试压"),
    "CY-P06": (None, None, "交样超时"),
    "CY-P07": ("CY-F03", 49, "本班走台"),
}


def test_seed_demo_locked_verification_still_holds():
    result = analyze(demo_rows(), 0.52)
    by_id = {row["sample_id"]: row for row in result["rows"]}
    for sample_id, (fixture, finish, decision) in LOCKED.items():
        row = by_id[sample_id]
        assert row["fixture"] == fixture, sample_id
        assert row["finish"] == finish, sample_id
        assert row["decision"] == decision, sample_id
    # 结果必须能被执行器按严格 JSON 落库（无 NaN、无 numpy 标量泄漏）。
    json.dumps(result, ensure_ascii=False, allow_nan=False)


def test_handoff_contains_reasons_and_quota():
    result = analyze(range_scenario_rows(), 0.52, supplement_quota=2)
    handoff = project_handoff(result, approved={"CY-R01"})
    deferred = {item["sample_id"]: item for item in handoff["deferred"]}
    assert set(deferred) >= {"CY-R02", "CY-R03", "CY-R04", "CY-R05"}
    denied = deferred["CY-R04"]
    assert denied["cause"] == "独立试压"
    assert "额度" in denied["reason"]
    assert denied["supplement"]["field"] in {"channel", "thickness"}
    waiting = deferred["CY-R02"]
    assert waiting["cause"] == "待补测"
    assert "排除" in waiting["reason"] and "minimax" in waiting["reason"]
    assert handoff["quota"]["used"] == 2 and handoff["quota"]["capacity"] == 2
    timeline = {item["sample_id"]: item for item in handoff["machine_timeline"]}
    assert timeline["CY-R01"]["finish"] == 8
    assert timeline["CY-R07"]["start"] == 8 and timeline["CY-R07"]["finish"] == 18
    assert handoff["stations"]["CY-F01"]["authorized"] == ["CY-R01"]


def test_quota_cap_two_grants_two_and_denies_rest():
    result = analyze(range_scenario_rows(), 0.52, supplement_quota=2)
    by_id = {row["sample_id"]: row for row in result["rows"]}
    assert by_id["CY-R01"]["decision"] == "本班走台"
    assert by_id["CY-R01"]["fixture"] == "CY-F01"
    assert (by_id["CY-R01"]["start"], by_id["CY-R01"]["finish"]) == (0, 8)
    # 两个跨族单领到额度进入待补测。
    assert by_id["CY-R02"]["decision"] == "待补测"
    assert by_id["CY-R03"]["decision"] == "待补测"
    assert by_id["CY-R02"]["supplement"]["field"] == "channel"
    # 额度耗尽后的跨族/宽范围单转独立试压，且缘由写明额度。
    assert by_id["CY-R04"]["decision"] == "独立试压"
    assert by_id["CY-R04"]["reason_code"] == "QUOTA_DENIED"
    assert by_id["CY-R05"]["decision"] == "独立试压"
    assert by_id["CY-R05"]["reason_code"] == "QUOTA_DENIED"
    assert result["quota"]["used"] == 2 and result["quota"]["remaining"] == 0
    # 等待单不挡低优先级确定单：R07 仍在 R01 结束后开工。
    assert by_id["CY-R07"]["decision"] == "本班走台"
    assert by_id["CY-R07"]["fixture"] == "CY-F03"
    assert (by_id["CY-R07"]["start"], by_id["CY-R07"]["finish"], by_id["CY-R07"]["setup"]) == (8, 18, 6)


def test_quota_cap_four_every_uncertain_order_gets_one_item():
    result = analyze(range_scenario_rows(), 0.52, supplement_quota=4)
    by_id = {row["sample_id"]: row for row in result["rows"]}
    for sample_id in ("CY-R02", "CY-R03", "CY-R04", "CY-R05"):
        row = by_id[sample_id]
        assert row["decision"] == "待补测"
        supplement = row["supplement"]
        assert supplement["quota_granted"] is True
        assert len(supplement["scores"]) == 5
        # 选中项必须确实是 minimax 最优（最坏存活数最小，并列按宽度/顺序）。
        best_worst = min(score["worst_remaining"] for score in supplement["scores"])
        assert supplement["worst_remaining"] == best_worst
        assert supplement["worst_elimination"] == len(row["candidate_families"]) - best_worst
    assert by_id["CY-R05"]["supplement"]["field"] == "thickness"
    assert result["quota"]["used"] == 4


def test_minimax_picks_unique_most_discriminating_column():
    # 三族：第 0 列允差带互不相交，其余四列在 x=1 处三带共点重叠。
    vectors = [
        np.array([0.0, 0.0, 0.0, 0.0, 0.0]),
        np.array([6.0, 1.0, 1.0, 1.0, 1.0]),
        np.array([12.0, 2.0, 2.0, 2.0, 2.0]),
    ]
    families = [_Family(v) for v in vectors]
    candidates = [Candidate(family=f, box_distance_sq=0.0) for f in families]
    box_lo = np.array([-2.0, 0.5, 0.5, 0.5, 0.5])
    box_hi = np.array([14.0, 1.5, 1.5, 1.5, 1.5])
    choice = choose_supplement_item(box_lo, box_hi, candidates, labels={
        "thickness": "厚度", "channel": "槽宽", "depth": "深度",
        "rebound": "回弹", "offset": "偏移",
    })
    assert choice.field == "thickness"
    assert choice.worst_remaining == 1
    assert choice.scores[0].worst_eliminated == 2
    for score in choice.scores[1:]:
        assert score.worst_remaining == 3


def test_candidate_and_stable_family_on_straddling_box():
    from src.business.families import Family

    families = [
        Family(key="f0", exemplar_id="T0", vector=np.array([0.0, 0.0, 0.0, 0.0, 0.0])),
        Family(key="f1", exemplar_id="T1", vector=np.array([6.0, 0.0, 0.0, 0.0, 0.0])),
    ]
    box_lo = np.array([-2.0, -0.2, -0.2, -0.2, -0.2])
    box_hi = np.array([8.0, 0.2, 0.2, 0.2, 0.2])
    candidates = candidate_families(box_lo, box_hi, families)
    assert [c.family.key for c in candidates] == ["f0", "f1"]
    assert stable_family(box_lo, box_hi, families) is None
    # 窄范围只在 f0 附近 -> 唯一稳定族。
    narrow_lo = np.array([-0.4, -0.1, -0.1, -0.1, -0.1])
    narrow_hi = np.array([0.4, 0.1, 0.1, 0.1, 0.1])
    assert stable_family(narrow_lo, narrow_hi, families).key == "f0"


def test_feedback_narrows_and_schedules_then_ledger_replays():
    rows = range_scenario_rows()
    base = [row for row in rows if row["split"] != "待排单"]
    rows5 = base + [row for row in rows if row["sample_id"] == "CY-R05"]

    initial = analyze(rows5, 0.52, supplement_quota=1)
    r05 = next(r for r in initial["rows"] if r["sample_id"] == "CY-R05")
    assert r05["decision"] == "待补测"
    assert r05["supplement"]["field"] == "thickness"

    # 实测厚度回到族中心 -> 收窄后可排产；额度台账恢复后重试不重复扣。
    narrowed = apply_measurements(rows5, [
        {"sample_id": "CY-R05", "field": "thickness", "value": 0.5},
    ])
    ledger = ShiftQuota.from_snapshot(initial["quota"])
    replanned = analyze(narrowed, 0.52, quota=ledger)
    again = next(r for r in replanned["rows"] if r["sample_id"] == "CY-R05")
    assert again["decision"] == "本班走台"
    assert again["fixture"] == "CY-F01"
    assert ledger.used == 1

    # 实测值仍超出夹具全范围允差 -> 用掉唯一补测项后定格独立试压并写明缘由。
    narrowed_bad = apply_measurements(rows5, [
        {"sample_id": "CY-R05", "field": "thickness", "value": 0.75},
    ])
    bad = analyze(narrowed_bad, 0.52,
                  quota=ShiftQuota.from_snapshot(initial["quota"]))
    bad_row = next(r for r in bad["rows"] if r["sample_id"] == "CY-R05")
    assert bad_row["decision"] == "独立试压"
    assert bad_row["reason_code"] == "SUPPLEMENT_STILL_UNFIT"
    assert "纸叠厚度" in bad_row["reason"] and "0.75" in bad_row["reason"]


def test_feedback_cross_family_still_ambiguous_uses_original_item():
    rows = range_scenario_rows()
    base = [row for row in rows if row["split"] != "待排单"]
    rows2 = base + [row for row in rows if row["sample_id"] == "CY-R02"]
    initial = analyze(rows2, 0.52, supplement_quota=1)
    narrowed = apply_measurements(rows2, [
        {"sample_id": "CY-R02", "field": "channel", "value": 0.95},
    ])
    replanned = analyze(narrowed, 0.52,
                        quota=ShiftQuota.from_snapshot(initial["quota"]))
    row = next(r for r in replanned["rows"] if r["sample_id"] == "CY-R02")
    assert row["decision"] == "独立试压"
    assert row["reason_code"] == "SUPPLEMENT_STILL_UNFIT"
    # 缘由必须指向首次选择并实际执行的补测项（槽宽），而不是重算后的其它列。
    assert row["supplement"]["field"] == "channel"
    assert "槽宽" in row["reason"] and "0.95" in row["reason"]


def test_csv_roundtrip_preserves_range_cells_and_policy():
    rows = range_scenario_rows()
    csv_text = render_csv(rows, [column["key"] for column in PROFILE["columns"]])
    parsed = parse_csv(csv_text, PROFILE["columns"])
    by_id = {row["sample_id"]: row for row in parsed}
    assert by_id["CY-R01"]["thickness"] == "0.46~0.54"
    assert by_id["CY-R02"]["channel"] == "0.7~2.6"
    result = analyze(parsed, 0.52, supplement_quota=2)
    decisions = {row["sample_id"]: row["decision"] for row in result["rows"]}
    assert decisions["CY-R01"] == "本班走台"
    assert decisions["CY-R02"] == "待补测"
    assert decisions["CY-R04"] == "独立试压"
    assert decisions["CY-R07"] == "本班走台"


def test_csv_accepts_bracket_range_syntax():
    header = ",".join(column["key"] for column in PROFILE["columns"])
    line = ("CY-X1,历史试条,0.5,0.9,0.24,12,0.21,,,,")
    bracket_line = 'CY-X2,待排单,"[0.46,0.54]",0.9,0.24,12,0.21,2,5,,30'
    csv_text = f"{header}\n{line}\n{bracket_line}\n"
    parsed = parse_csv(csv_text, PROFILE["columns"])
    target = next(row for row in parsed if row["sample_id"] == "CY-X2")
    assert target["thickness"] == "0.46~0.54"


class _Family:
    def __init__(self, vector):
        self.key = f"f{int(vector[0])}"
        self.exemplar_id = self.key
        self.vector = vector
