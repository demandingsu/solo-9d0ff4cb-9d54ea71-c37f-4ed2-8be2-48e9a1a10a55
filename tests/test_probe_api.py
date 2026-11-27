"""探头试算 API 集成测试。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(str(tmp_path / "kiln.db"))
    with TestClient(app) as c:
        yield c


def add(client, **kwargs):
    payload = {"slots": 1, "glaze": "A", "temp_min": 1180, "temp_max": 1220}
    payload.update(kwargs)
    r = client.post("/pieces", json=payload)
    assert r.status_code == 201, r.text
    return r.json()["created"][0]


def trial(client, body):
    return client.post("/kiln/probe-trial", json=body)


BASE_BODY = {
    "active_probe": "PROBE-SPARE-02",
    "reference_probe": "PROBE-REF-01",
    "reference_correction": 3,
    "comparisons": [
        {"active_reading": 1203, "reference_reading": 1200, "diff_min": 2, "diff_max": 5},
        {"active_reading": 1186, "reference_reading": 1185, "diff_min": -1, "diff_max": 3},
    ],
}


def test_probe_trial_docs_and_openapi(client):
    assert client.get("/docs").status_code == 200
    spec = client.get("/openapi.json").json()
    assert "/kiln/probe-trial" in spec["paths"]
    assert "探头试算" in {t["name"] for t in spec["tags"]}


def test_trial_ok_end_to_end(client):
    p1 = add(client, code="A1", temp_min=1180, temp_max=1220)
    p2 = add(client, code="A2", temp_min=1190, temp_max=1230)
    r = client.post("/kiln/load", json={"piece_ids": [p1["id"], p2["id"]]})
    assert r.status_code == 200
    revision_before = client.get("/kiln").json()["revision"]

    resp = trial(client, BASE_BODY)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok"
    assert body["revision"] == revision_before
    assert body["common_temperature"] == {"min": 1190, "max": 1220}
    # cr=3：c1 => x∈[-2,1]，c2 => x∈[0,4]，交集 [0,1]
    assert body["correction_min"] == 0
    assert body["correction_max"] == 1
    assert body["comparison_count"] == 2
    # 读数范围 1190–1219℃；上界因 0.1℃ 修正不能取端点 1220
    assert body["reading_min"]["value"] == 1190
    assert body["reading_max"]["value"] == 1219
    assert body["reading_min"]["limiting_piece_ids"] == [p2["id"]]
    assert body["reading_max"]["limiting_piece_ids"] == [p1["id"]]
    assert body["reading_min"]["limiting_evidence"][0]["comparison_index"] == 2
    assert body["reading_max"]["limiting_evidence"][0]["comparison_index"] == 1

    # 只读：版本号与装窑状态不变
    state = client.get("/kiln").json()
    assert state["revision"] == revision_before
    assert state["loaded_piece_count"] == 2


def test_trial_unbounded_when_no_comparison(client):
    add(client)
    body = {**BASE_BODY, "comparisons": []}
    body = trial(client, body).json()
    assert body["status"] == "unbounded"
    assert body["correction_min"] is None and body["correction_max"] is None
    assert body["reading_min"] is None and body["reading_max"] is None


def test_trial_contradiction(client):
    add(client)
    body = {
        **BASE_BODY,
        "reference_correction": 0,
        "comparisons": [
            {"active_reading": 1203, "reference_reading": 1200, "diff_min": 2, "diff_max": 5},
            {"active_reading": 1212, "reference_reading": 1210, "diff_min": -5, "diff_max": -2},
        ],
    }
    out = trial(client, body).json()
    assert out["status"] == "contradiction"
    assert out["correction_min"] == 2 and out["correction_max"] == -2
    assert out["reading_min"] is None


def test_trial_empty_kiln(client):
    out = trial(client, BASE_BODY).json()
    assert out["status"] == "empty_kiln"
    assert out["common_temperature"] is None
    # 空窑也先做修正定界并回传
    assert (out["correction_min"], out["correction_max"]) == (0, 1)
    assert out["reading_min"] is None


def test_trial_bounded_but_no_usable_reading(client):
    p = add(client, temp_min=1200, temp_max=1200)
    assert client.post("/kiln/load", json={"piece_ids": [p["id"]]}).status_code == 200
    body = {
        **BASE_BODY,
        "reference_correction": 0,
        "comparisons": [
            {"active_reading": 1201, "reference_reading": 1200, "diff_min": 5, "diff_max": 15}
        ],
    }
    out = trial(client, body).json()
    assert out["status"] == "no_usable_reading"
    assert (out["correction_min"], out["correction_max"]) == (-15, -5)
    # 有界却无可用整度读数：两个理论边界仍回传并附限制来源
    assert out["reading_min"]["value"] == 1202
    assert out["reading_max"]["value"] == 1200
    assert out["reading_min"]["limiting_piece_ids"] == [p["id"]]
    assert out["reading_max"]["limiting_evidence"][0]["comparison_index"] == 1


def test_trial_reflects_new_revision_after_load(client):
    p = add(client)
    before = trial(client, BASE_BODY).json()
    # 登记即递增版本，因此空窑快照版本为 1；入窑后再递增
    assert before["status"] == "empty_kiln" and before["revision"] == 1
    client.post("/kiln/load", json={"piece_ids": [p["id"]]})
    after = trial(client, BASE_BODY).json()
    assert after["status"] == "ok" and after["revision"] == 2
    assert after["common_temperature"] == {"min": 1180, "max": 1220}


def test_trial_request_validation(client):
    add(client)
    # 温差下限大于上限
    bad_diff = {
        **BASE_BODY,
        "comparisons": [
            {"active_reading": 1, "reference_reading": 1, "diff_min": 9, "diff_max": 2}
        ],
    }
    assert trial(client, bad_diff).status_code == 422
    # 在用/参比探头同名
    same_probe = {**BASE_BODY, "active_probe": "SAME", "reference_probe": "SAME"}
    assert trial(client, same_probe).status_code == 422
    # 超出最多 40 条比对
    too_many = {
        **BASE_BODY,
        "comparisons": [
            {"active_reading": 1, "reference_reading": 1, "diff_min": 0, "diff_max": 1}
            for _ in range(41)
        ],
    }
    assert trial(client, too_many).status_code == 422
    # 修正值超出 ±50.0℃（±500 个 0.1℃）
    bad_corr = {**BASE_BODY, "reference_correction": 501}
    assert trial(client, bad_corr).status_code == 422
    # 多余字段拒绝
    extra = {**BASE_BODY, "unexpected": 1}
    assert trial(client, extra).status_code == 422
    # 缺少必填字段
    assert trial(client, {"reference_probe": "R", "reference_correction": 0}).status_code == 422
