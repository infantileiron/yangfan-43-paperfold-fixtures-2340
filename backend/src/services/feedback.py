"""实测回传：收窄区间后用同一当班额度台账重新判定本班计划。"""

import logging
from uuid import uuid4

from fastapi import HTTPException

from src.business.algorithm import analyze
from src.business.feedback import apply_measurements
from src.business.supplement import ShiftQuota
from src.config.settings import ARTIFACTS, Session
from src.constants.workflow import Stage
from src.models.dataset import Dataset
from src.services import reviews, runs
from src.services.audit import record
from src.services.exports import result_keys
from src.schemas.resources import run_view
from src.utils.csv_data import render_csv

log = logging.getLogger(__name__)


def _write_artifact(run_id: str, result: dict) -> str:
    artifact = f"{run_id}-fb-{uuid4().hex[:8]}.csv"
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    path = ARTIFACTS / artifact
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        "﻿" + render_csv(result["rows"], result_keys(), protect=True),
        encoding="utf-8",
    )
    temporary.replace(path)
    return artifact


def submit(run_id: str, body, actor: str):
    measurements = [measurement.model_dump() for measurement in body.measurements]
    with Session.begin() as db:
        run = runs.require(db, run_id)
        if run.status != Stage.SUCCEEDED.value or run.result is None:
            raise HTTPException(409, "实算成功后才能回传实测并重新判定。")
        if reviews.lookup(db, run_id) is not None:
            raise HTTPException(409, "该计算单已有复核决定；补测回传请基于新的计算单重新规划。")
        dataset = db.get(Dataset, run.dataset_id)
        if dataset is None:
            raise HTTPException(404, "数据版本不存在。")

        old_result = run.result
        try:
            narrowed_rows = apply_measurements(dataset.rows, measurements)
            ledger = ShiftQuota.from_snapshot(old_result.get("quota"))
            result = analyze(
                narrowed_rows, run.parameter,
                supplement_quota=run.supplement_quota, quota=ledger,
            )
            artifact = _write_artifact(run.id, result)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception:
            log.exception("Run %s feedback re-judge failed", run_id)
            raise HTTPException(500, "实测回传后的重新判定失败，请检查输入。")

        # 重新判定结果即当前班次口径：仍在补测队列的单在重算时以幂等重放
        # 保留首次选型；额度台账的 claims 保留跨轮次的完整领用历史。
        result["feedback_note"] = body.note

        run.result = result
        run.artifact = artifact
        record(db, actor, "run_feedback", run.id)
        return run_view(run, include_result=True)
