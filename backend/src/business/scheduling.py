"""单工位排产：优先级/时限序列 + 区间全范围同族判定 + 补测额度联动。

点值短单沿用原消息传递簇与逐列允差闸门（保证既有演示班次结果不变）；
只量出范围的短单走区间路径：

1. 以历史试条 AP 代表为族，按允差带找全候选族；
2. 仅当最近族代表在整个区间内唯一稳定、且同族同一夹具在全范围逐列合格时排产；
3. 跨族或全范围不合用的单最多选一项补测（minimax 排除候选族），
   向当班共享额度领用一个幂等槽位；领到则 ``待补测`` 且不占压机时序，
   没领到则转 ``独立试压`` 并在原因中写明；
4. 已领过补测的单在实测回传重判时仍不合用，直接 ``独立试压``（每单最多一项）。
"""

from __future__ import annotations

import numpy as np

from .clustering import cluster
from .families import (
    assign_fixture_families,
    build_history_families,
    candidate_families,
    fixture_covers_range,
    scaled_box,
    stable_family,
)
from .profile import PROFILE
from .ranges import FEATURE_KEYS, row_intervals
from .supplement import ShiftQuota, choose_supplement_item, feature_labels

MINUTES_PER_PRESS = 2
DEFAULT_SUPPLEMENT_QUOTA = int(PROFILE.get("supplement_quota", {}).get("default", 4))

REASON_SCHEDULED_POINT = (
    "同属消息传递族代表 {exemplar}，夹具 {fixture} 与本单五列标准化偏差均不超过 1 个允差；"
    "{setup_text}，{finish} 分钟内交样。"
)
REASON_PRESS_SHORT = (
    "与代表 {exemplar} 同族且逐列允差内的夹具 {fixtures} 压次余额不足："
    "本单需 {presses} 压，当前余额 {balances}。"
)
REASON_DUE = (
    "同族合用夹具 {fixtures} 受当前压机时钟与换模分钟约束，最早 {end} 分钟结束，"
    "晚于交样时限 {due} 分钟。"
)
REASON_NO_FIXTURE = (
    "消息传递分族中本单代表为 {exemplar}，在库夹具无一同时满足同簇与五列逐列允差，"
    "按规则留作独立试压。"
)


def _base_item(job: dict, presses: int, due: int, exemplar: str | None) -> dict:
    return dict(sample_id=job["sample_id"], exemplar=exemplar, fixture=None,
                presses=presses, due=due, start=None, finish=None, setup=0,
                decision="独立试压", reason="", reason_code=None,
                family=None, candidate_families=None, supplement=None)


def _setup_text(setup: int, reused: bool) -> str:
    return "续用同一夹具免调机" if reused else f"占用换模 {setup} 分钟"


def _range_text(intervals) -> str:
    parts = [f"{interval.lo:g}" if interval.is_point
             else f"[{interval.lo:g}~{interval.hi:g}]"
             for interval in intervals]
    return "(" + ", ".join(parts) + ")"


def plan_shift(rows, features, representatives, *, parameter: float = 0.52,
               quota: ShiftQuota | None = None,
               supplement_quota: int | None = None):
    stock = [i for i, row in enumerate(rows) if row["split"] == "夹具"]
    pending = [i for i, row in enumerate(rows) if row["split"] == "待排单"]
    history_indices = [i for i, row in enumerate(rows) if row["split"] == "历史试条"]
    available = {i: int(rows[i]["presses"]) for i in stock}

    if quota is None:
        capacity = DEFAULT_SUPPLEMENT_QUOTA if supplement_quota is None else int(supplement_quota)
        quota = ShiftQuota(capacity)
    labels = feature_labels()

    output: list[dict] = []
    plans: list[dict] = []
    last_fixture = None
    clock = 0
    family_model = None
    fixture_family: dict[int, str] = {}

    def ensure_family_model():
        nonlocal family_model, fixture_family
        if family_model is not None:
            return family_model, fixture_family
        history_matrix = features[np.asarray(history_indices, dtype=int)]
        history_reps, _ = cluster(history_matrix, parameter)
        family_model = build_history_families(rows, features, history_indices, history_reps)
        fixture_family = assign_fixture_families(rows, features, stock, family_model)
        return family_model, fixture_family

    ordered_pending = sorted(
        pending,
        key=lambda i: (-rows[i]["priority"], rows[i]["due"], rows[i]["sample_id"]),
    )
    for i in ordered_pending:
        job = rows[i]
        presses, due = int(job["presses"]), int(job["due"])
        intervals = row_intervals(job)

        if all(interval.is_point for interval in intervals):
            item = _base_item(job, presses, due, rows[representatives[i]]["sample_id"])
            prior_claim = quota.get(f"supplement:{job['sample_id']}")
            item, clock, last_fixture = _process_point(
                item, i, rows, features, representatives, stock,
                available, clock, last_fixture, presses, due, prior_claim, labels,
            )
        else:
            item, clock, last_fixture, plan = _process_range(
                job, rows, features, intervals, stock,
                ensure_family_model, available, clock, last_fixture,
                presses, due, quota, labels,
            )
            if plan is not None:
                plans.append(plan)
        output.append(item)

    remaining = {rows[i]["sample_id"]: count for i, count in available.items()}
    return output, remaining, quota, plans


def _process_point(item, i, rows, features, representatives, stock,
                   available, clock, last_fixture, presses, due,
                   prior_claim=None, labels=None):
    """点值单：与原 ``assign`` 完全一致的同族/逐列允差闸门与选优。"""
    options = []
    capacity_short = []
    due_short = []
    for j in stock:
        difference = features[i] - features[j]
        if representatives[i] != representatives[j] or np.max(np.abs(difference)) > 1:
            continue
        if available[j] < presses:
            if item["decision"] == "独立试压":
                item["decision"] = "压次不足"
            capacity_short.append(j)
            continue
        reused = last_fixture == j
        setup = 0 if reused else int(rows[j]["setup"])
        end = clock + setup + MINUTES_PER_PRESS * presses
        if end > due:
            item["decision"] = "交样超时"
            due_short.append((j, setup, end))
            continue
        options.append((end, float(np.dot(difference, difference)),
                        rows[j]["sample_id"], j, setup))
    if options:
        end, _, fixture_id, j, setup = min(options)
        available[j] -= presses
        item.update(fixture=fixture_id, start=clock, finish=end, setup=setup,
                    decision="本班走台", reason_code="SCHEDULED")
        item["reason"] = REASON_SCHEDULED_POINT.format(
            exemplar=item["exemplar"], fixture=fixture_id,
            setup_text=_setup_text(setup, setup == 0),
            finish=end)
        return item, end, j
    if item["decision"] == "压次不足" and capacity_short:
        item["reason_code"] = "PRESSURE_SHORT"
        item["reason"] = REASON_PRESS_SHORT.format(
            exemplar=item["exemplar"],
            fixtures="、".join(rows[j]["sample_id"] for j in capacity_short),
            presses=presses,
            balances="、".join(str(available[j]) for j in capacity_short),
        )
    elif item["decision"] == "交样超时" and due_short:
        best_j, _setup, end = min(due_short, key=lambda triple: triple[2])
        item["reason_code"] = "DUE_TIMEOUT"
        item["reason"] = REASON_DUE.format(
            fixtures="、".join(rows[j]["sample_id"] for j, _, _ in due_short),
            end=end, due=due)
    else:
        item["reason_code"] = "NO_FIXTURE"
        item["reason"] = REASON_NO_FIXTURE.format(exemplar=item["exemplar"])

    if prior_claim is not None and item["fixture"] is None:
        _apply_prior_supplement_verdict(item, rows[i], intervals=row_intervals(rows[i]),
                                        prior_claim=prior_claim, labels=labels or feature_labels())
    return item, clock, last_fixture


def _apply_prior_supplement_verdict(item: dict, job: dict, intervals,
                                    prior_claim, labels: dict) -> None:
    """实测回传重判时，已用过唯一补测项的单仍未排上：定格为独立试压并写明缘由。"""
    sid = str(job["sample_id"])
    field_name = prior_claim.field or (prior_claim.detail or {}).get("field")
    field_label = labels.get(field_name, field_name or "所选截面")
    measured_text = ""
    if field_name in FEATURE_KEYS:
        interval = intervals[FEATURE_KEYS.index(field_name)]
        if interval.is_point:
            measured_text = f"（实测 {interval.lo:g}）"
    detail = prior_claim.detail or {}
    item["supplement"] = {
        **detail,
        "field": field_name or detail.get("field"),
        "label": field_label,
        "claim_key": prior_claim.key,
        "quota_granted": prior_claim.granted,
        "replayed": True,
    }
    if prior_claim.granted:
        item["reason_code"] = "SUPPLEMENT_STILL_UNFIT"
        item["reason"] = (
            f"{sid} 已按「{field_label}」完成唯一一项补测{measured_text}并收窄范围，"
            "重判后仍不能确认始终同族且同一夹具在整个范围内合用，按规则留作独立试压。"
        )
    else:
        item["reason_code"] = "QUOTA_DENIED"
        item["reason"] = (
            f"{sid} 拟补测「{field_label}」但当班额度未领到；"
            "实测收窄后仍无全范围合用夹具，按规则留作独立试压。"
        )


def _process_range(job, rows, features, intervals, stock,
                   ensure_family_model, available, clock,
                   last_fixture, presses, due, quota: ShiftQuota, labels):
    sid = str(job["sample_id"])
    families, fixture_family = ensure_family_model()
    box_lo, box_hi = scaled_box(intervals)
    candidates = candidate_families(box_lo, box_hi, families)
    candidate_ids = [candidate.family.exemplar_id for candidate in candidates]
    item = _base_item(
        job, presses, due,
        exemplar=candidates[0].family.exemplar_id if candidates else None,
    )
    item["candidate_families"] = candidate_ids

    if not candidates:
        item["decision"] = "独立试压"
        item["reason_code"] = "NO_CANDIDATE_FAMILY"
        item["reason"] = (
            f"{sid} 的截面范围 {_range_text(intervals)} 与全部族代表的逐列允差带均不相交，"
            "无法确定可能的族，按规则留作独立试压。"
        )
        return item, clock, last_fixture, None

    stable = stable_family(box_lo, box_hi, families)
    item["family"] = stable.key if stable is not None else None

    # 仅当最近族在整个区间唯一稳定时，才在该族夹具中找“全范围合用”的同一夹具。
    covering = []
    if stable is not None:
        for j in stock:
            if fixture_family.get(j) != stable.key:
                continue
            covers, worst = fixture_covers_range(intervals, rows[j])
            if covers:
                covering.append((j, worst))

    options = []
    capacity_short = []
    due_short = []
    for j, worst in covering:
        if available[j] < presses:
            capacity_short.append((j, available[j]))
            continue
        reused = last_fixture == j
        setup = 0 if reused else int(rows[j]["setup"])
        end = clock + setup + MINUTES_PER_PRESS * presses
        if end > due:
            due_short.append((j, setup, end))
            continue
        fixture_vector = features[j]
        worst_distance_sq = sum(
            max(box_lo[k] - fixture_vector[k], 0.0,
                fixture_vector[k] - box_hi[k]) ** 2
            for k in range(len(box_lo))
        )
        options.append((end, worst_distance_sq, rows[j]["sample_id"], j, setup, worst))

    if stable is not None and options:
        end, _distance, fixture_id, j, setup, worst = min(options)
        available[j] -= presses
        item.update(fixture=fixture_id, start=clock, finish=end, setup=setup,
                    decision="本班走台", reason_code="SCHEDULED",
                    exemplar=stable.exemplar_id)
        item["reason"] = (
            f"范围 {_range_text(intervals)} 在整个区间内最近族始终为 {stable.exemplar_id}；"
            f"夹具 {fixture_id} 对五个截面在全范围逐列满足允差（最大标准化偏差 {worst:.2f}≤1），"
            f"{_setup_text(setup, last_fixture == j)}，{end} 分钟内可交样，安排本班走台。"
        )
        return item, end, j, None

    # 族已稳定、夹具也能覆盖全范围，但压次或时限不够：硬约束，补测不能解决。
    if stable is not None and capacity_short and not options:
        item["decision"] = "压次不足"
        item["reason_code"] = "PRESSURE_SHORT"
        item["reason"] = REASON_PRESS_SHORT.format(
            exemplar=stable.exemplar_id,
            fixtures="、".join(rows[j]["sample_id"] for j, _ in capacity_short),
            presses=presses,
            balances="、".join(str(balance) for _, balance in capacity_short),
        )
        return item, clock, last_fixture, None

    if stable is not None and due_short and not options and not capacity_short:
        best_j, _setup, end = min(due_short, key=lambda triple: triple[2])
        item["decision"] = "交样超时"
        item["reason_code"] = "DUE_TIMEOUT"
        item["reason"] = REASON_DUE.format(
            fixtures="、".join(rows[j]["sample_id"] for j, _, _ in due_short),
            end=end, due=due)
        return item, clock, last_fixture, None

    # 跨族（最近族随范围变化）或稳定族无全范围合用夹具：每单最多补测一项。
    choice = choose_supplement_item(box_lo, box_hi, candidates, labels)
    choice_dict = choice.as_dict()
    claim_key = f"supplement:{sid}"
    claim = quota.claim(claim_key, sample_id=sid, field=choice.field, detail=choice_dict)
    candidate_text = "、".join(candidate_ids)
    plan = {
        "sample_id": sid,
        "candidate_families": candidate_ids,
        "stable_family": stable.exemplar_id if stable is not None else None,
        "item": choice_dict,
        "claim": {"key": claim_key, "granted": claim.granted, "replayed": claim.replayed},
        "quota": {"capacity": quota.capacity, "used": quota.used,
                  "remaining": quota.remaining},
    }

    if claim.replayed:
        # 实测回传后的重判：该单的唯一补测项以首次领用记录为准，不能再选第二项。
        original = claim.detail or choice_dict
        original_field = claim.field or original.get("field")
        original_label = labels.get(original_field, original.get("label", original_field))
        measured_text = ""
        if original_field in FEATURE_KEYS:
            original_interval = intervals[FEATURE_KEYS.index(original_field)]
            if original_interval.is_point:
                measured_text = f"（实测 {original_interval.lo:g}）"
        item["supplement"] = {
            **original,
            "field": original_field,
            "label": original_label,
            "claim_key": claim_key,
            "quota_granted": claim.granted,
            "replayed": True,
        }
        if claim.granted:
            item["decision"] = "独立试压"
            item["reason_code"] = "SUPPLEMENT_STILL_UNFIT"
            item["reason"] = (
                f"{sid} 已按「{original_label}」完成唯一一项补测{measured_text}并收窄范围，"
                f"重判后候选族仍为 {candidate_text} 或无同一夹具在整个范围内合用，"
                "按规则留作独立试压。"
            )
        else:
            item["decision"] = "独立试压"
            item["reason_code"] = "QUOTA_DENIED"
            item["reason"] = (
                f"{sid} 跨候选族 {candidate_text}，拟补测「{original_label}」，"
                "但当班补测额度此前未领到；实测收窄后仍不能确认全范围合用夹具，留作独立试压。"
            )
        plan["item"] = item["supplement"]
        plan["decision"] = item["decision"]
        plan["reason_code"] = item["reason_code"]
        return item, clock, last_fixture, plan

    item["supplement"] = {
        **choice_dict,
        "claim_key": claim_key,
        "quota_granted": claim.granted,
        "replayed": claim.replayed,
    }

    if claim.granted:
        item["decision"] = "待补测"
        item["reason_code"] = "SUPPLEMENT_PENDING"
        item["reason"] = (
            f"{sid} 的截面范围 {_range_text(intervals)} 可能属于族 {candidate_text}"
            f"（共 {len(candidate_ids)} 个候选族），最近族在整个范围内不能保持唯一，"
            "或无同一夹具覆盖全范围。选择补测「" + choice.label + "」：最坏情况下仍有 "
            f"{choice.worst_remaining}/{len(candidate_ids)} 个候选族存活，"
            f"即至少可排除 {len(candidate_ids) - choice.worst_remaining} 族"
            "（minimax 最优）。已领用当班补测额度 "
            f"{quota.used}/{quota.capacity}；等实测回传收窄范围后再判，"
            "本单不占用压机时序，不挡已确定的单。"
        )
        plan["decision"] = "待补测"
        plan["reason_code"] = "SUPPLEMENT_PENDING"
        return item, clock, last_fixture, plan

    item["decision"] = "独立试压"
    item["reason_code"] = "QUOTA_DENIED"
    item["reason"] = (
        f"{sid} 的截面范围可能属于族 {candidate_text}，按 minimax 应补测「{choice.label}」"
        f"（最坏情况下至少排除 {len(candidate_ids) - choice.worst_remaining} 族），"
        f"但当班补测额度 {quota.capacity} 项已被并发领用完毕，本次领用未扣减；"
        "没领到额度的跨族单留作独立试压。"
    )
    plan["decision"] = "独立试压"
    plan["reason_code"] = "QUOTA_DENIED"
    return item, clock, last_fixture, plan


def assign(rows, features, representatives):
    """兼容旧调用：返回 ``(output, remaining)``。"""
    output, remaining, _quota, _plans = plan_shift(rows, features, representatives)
    return output, remaining
