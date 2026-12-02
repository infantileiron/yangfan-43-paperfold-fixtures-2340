"""HTTP 全链路测试（SQLite + TestClient，不依赖 Postgres/Redis/Worker 进程）。

覆盖：登录鉴权、CSV 区间导入、提交计算、内联执行、交接接口缘由与额度、
实测回传端点的收窄再判、复核后锁定与参数校验。
"""

import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="cp-api-test-"))
# 强制使用本测试专用的 SQLite，避免撞上环境里可能存在的 Postgres/其他测试库。
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP / 'api_test.db'}?check_same_thread=False"
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ["JWT_SECRET"] = "ci-test-jwt-secret-" + "x" * 48
os.environ["JWT_ISSUER"] = "ci-test-issuer"
os.environ["ARTIFACTS_DIR"] = str(_TMP / "artifacts")
os.environ["SEED_DEMO"] = "false"
(_TMP / "artifacts").mkdir(parents=True, exist_ok=True)

import pytest
from fastapi.testclient import TestClient

from src.config.settings import Session, engine
from src.main import app
from src.models.account import Account
from src.utils.passwords import hash_password
from migrations.bootstrap import migrate

from src.business.profile import PROFILE
from src.business.scenario import range_scenario_rows
from src.utils.csv_data import render_csv

PASSWORD = "Yangfan-demo-2026"
CSV_TEXT = render_csv(range_scenario_rows(), [column["key"] for column in PROFILE["columns"]])


@pytest.fixture(scope="module")
def client():
    migrate(engine)
    with Session() as db:
        for email, role in (("analyst@demo.local", "analyst"),
                            ("reviewer@demo.local", "reviewer")):
            if db.get(Account, email) is None:
                db.add(Account(email=email, role=role, password_hash=hash_password(PASSWORD)))
        db.commit()
    with TestClient(app) as test_client:
        yield test_client


def _login(client, email="analyst@demo.local"):
    response = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def _import_dataset(client, headers):
    response = client.post("/api/datasets", headers=headers,
                          json={"name": "区间补测场景", "csv": CSV_TEXT})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _submit_run(client, headers, dataset_id, quota=None):
    payload = {"dataset_id": dataset_id, "label": "区间班次", "parameter": 0.52}
    if quota is not None:
        payload["supplement_quota"] = quota
    response = client.post("/api/runs", headers=headers, json=payload)
    assert response.status_code == 202, response.text
    return response.json()["id"]


def _run_inline(run_id):
    # 直接驱动 worker 的认领-执行逻辑（测试环境无独立 worker）。
    from src.services import executor

    job = executor.claim()
    assert job is not None
    assert job[0] == run_id
    executor.execute(job)


def _wait_succeeded(client, headers, run_id):
    response = client.get(f"/api/runs/{run_id}", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "succeeded", body
    return body


def test_domain_requires_auth(client):
    response = client.get("/api/domain/crease-press-board/whatever")
    assert response.status_code == 401


def test_full_range_flow_and_handoff_reasons(client):
    headers = _login(client)
    dataset_id = _import_dataset(client, headers)
    run_id = _submit_run(client, headers, dataset_id, quota=2)
    _run_inline(run_id)
    body = _wait_succeeded(client, headers, run_id)
    assert body["supplement_quota"] == 2

    domain = client.get(f"/api/domain/crease-press-board/{run_id}", headers=headers)
    assert domain.status_code == 200, domain.text
    handoff = domain.json()
    by_sample = {row["sample_id"]: row for row in handoff["rows"]}

    assert by_sample["CY-R01"]["decision"] == "本班走台"
    assert by_sample["CY-R01"]["fixture"] == "CY-F01"
    assert by_sample["CY-R02"]["decision"] == "待补测"
    assert by_sample["CY-R02"]["supplement"]["field"] == "channel"
    assert by_sample["CY-R04"]["decision"] == "独立试压"
    assert by_sample["CY-R04"]["reason_code"] == "QUOTA_DENIED"
    assert handoff["quota"] == {
        "capacity": 2, "used": 2, "remaining": 0,
        "claims": handoff["quota"]["claims"],
    }
    assert len(handoff["quota"]["claims"]) == 4  # R02,R03 授予；R04,R05 拒绝各留记录

    deferred = {item["sample_id"]: item for item in handoff["deferred"]}
    assert deferred["CY-R02"]["reason"] and "minimax" in deferred["CY-R02"]["reason"]
    assert "额度" in deferred["CY-R04"]["reason"]
    timeline = {item["sample_id"]: item for item in handoff["machine_timeline"]}
    assert timeline["CY-R07"]["finish"] == 18

    # 分析 CSV 导出包含全部 10 个结果列。
    csv_response = client.get(f"/api/runs/{run_id}/csv", headers=headers)
    assert csv_response.status_code == 200
    assert "CY-R02" in csv_response.text and "待补测" in csv_response.text


def test_feedback_endpoint_rejudges_and_review_locks(client):
    headers = _login(client)
    dataset_id = _import_dataset(client, headers)  # 同内容哈希 -> 复用已有数据集
    run_id = _submit_run(client, headers, dataset_id, quota=4)
    _run_inline(run_id)
    _wait_succeeded(client, headers, run_id)

    feedback = client.post(
        f"/api/runs/{run_id}/feedback", headers=headers,
        json={"measurements": [{"sample_id": "CY-R05", "field": "thickness", "value": 0.5}],
              "note": "实测厚度 0.50mm，收窄厚度范围。"},
    )
    assert feedback.status_code == 200, feedback.text
    result = feedback.json()["result"]
    r05 = next(row for row in result["rows"] if row["sample_id"] == "CY-R05")
    assert r05["decision"] == "本班走台"
    # 全量重排：R01 已先用 F01（0–8，含换模 4 分钟），R05 收窄后续用 F01 免调机。
    assert r05["fixture"] == "CY-F01"
    assert (r05["start"], r05["finish"], r05["setup"]) == (8, 12, 0)

    domain = client.get(f"/api/domain/crease-press-board/{run_id}", headers=headers).json()
    timeline = {item["sample_id"]: item for item in domain["machine_timeline"]}
    assert "CY-R05" in timeline

    # 非法截面字段 -> 422。
    bad = client.post(
        f"/api/runs/{run_id}/feedback", headers=headers,
        json={"measurements": [{"sample_id": "CY-R02", "field": "nope", "value": 1}]},
    )
    assert bad.status_code == 422

    # 复核员签发后，回传重判被锁定。
    reviewer_headers = _login(client, "reviewer@demo.local")
    review = client.post(
        f"/api/runs/{run_id}/review", headers=reviewer_headers,
        json={"decision": "approve", "samples": ["CY-R01", "CY-R05"],
              "note": "走台计划与补测回传后结果核对无误，签发。"},
    )
    assert review.status_code == 201, review.text
    locked = client.post(
        f"/api/runs/{run_id}/feedback", headers=headers,
        json={"measurements": [{"sample_id": "CY-R02", "field": "channel", "value": 0.95}]},
    )
    assert locked.status_code == 409

    # 签发后的交接 CSV 可下载且只含勾选项。
    handoff_csv = client.get(f"/api/runs/{run_id}/handoff.csv", headers=reviewer_headers)
    assert handoff_csv.status_code == 200
    assert "CY-R01" in handoff_csv.text and "CY-R05" in handoff_csv.text
    assert "CY-R02" not in handoff_csv.text


def test_run_parameter_validation(client):
    headers = _login(client)
    dataset_id = _import_dataset(client, headers)
    response = client.post("/api/runs", headers=headers,
                           json={"dataset_id": dataset_id, "label": "坏参数", "parameter": 9.9})
    assert response.status_code == 422
    bad_quota = client.post("/api/runs", headers=headers,
                            json={"dataset_id": dataset_id, "label": "坏额度",
                                  "parameter": 0.52, "supplement_quota": 999})
    assert bad_quota.status_code == 422
