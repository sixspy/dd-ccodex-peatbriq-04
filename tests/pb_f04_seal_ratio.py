"""pb_f04 · 甲红：结批封印后仍有人手改压砖配比点（正式栏）且落新版本。

主链路「机次结批后禁手改压砖配比点」采用甲写法：
结批封印与配比点只读快照同事务固化；封印后任何手改请求服务端直接失败且不落新版本。
"""
from __future__ import annotations

MIX_V1 = {
    "peat_pct": 62.0,
    "sand_pct": 30.0,
    "binder_pct": 8.0,
    "moisture_target_pct": 28.0,
}
MIX_V2 = {
    "peat_pct": 60.0,
    "sand_pct": 32.0,
    "binder_pct": 8.0,
    "moisture_target_pct": 26.0,
}


def _patch(client, auth, point_id, body):
    payload = dict(body)
    payload["expected_version"] = 1
    payload["reason"] = "含水偏高调砂"
    return client.patch(f"/api/ratio-points/{point_id}", headers=auth, json=payload)


def test_open_shift_ratio_edit_creates_next_version(client, auth, open_ratio):
    r = _patch(client, auth, open_ratio["point_id"], MIX_V2)
    assert r.status_code == 200, r.text
    point = r.json()["point"]
    assert point["version"] == 2
    assert point["formal"] == 1
    detail = client.get(f"/api/ratio-points/{open_ratio['point_id']}", headers=auth).json()
    versions = {v["version"]: v for v in detail["versions"]}
    assert versions[1]["formal"] == 0
    assert versions[1]["superseded_by"] == point["id"]
    assert versions[2]["formal"] == 1


def test_seal_snapshots_ratio_point_in_same_token(client, auth, sealed_ratio):
    detail = sealed_ratio["detail"]
    point = detail["point"]
    assert point["sealed"] == 1
    assert point["seal_token"] == sealed_ratio["batch"]["batch_token"]
    assert point["version"] == 1
    assert point["formal"] == 1
    for key, val in MIX_V1.items():
        assert float(point[key]) == val
    assert point["editable"] is False


def test_patch_after_seal_fails_and_writes_no_new_version(client, auth, sealed_ratio):
    before = len(sealed_ratio["detail"]["versions"])
    r = _patch(client, auth, sealed_ratio["point_id"], MIX_V2)
    assert r.status_code in (400, 409), r.text
    assert "封印" in r.json()["detail"] or "已结批" in r.json()["detail"]
    detail = client.get(f"/api/ratio-points/{sealed_ratio['point_id']}", headers=auth).json()
    assert len(detail["versions"]) == before
    assert [v["version"] for v in detail["versions"]] == [1]
    point = detail["point"]
    assert point["version"] == 1
    assert float(point["peat_pct"]) == MIX_V1["peat_pct"]
    assert float(point["sand_pct"]) == MIX_V1["sand_pct"]


def test_create_new_point_after_seal_rejected(client, auth, sealed_ratio):
    payload = dict(MIX_V2)
    payload.update(
        {
            "shift_id": sealed_ratio["shift_id"],
            "point_code": "RP-RATIO-LATE",
            "label": "补录配比点",
        }
    )
    r = client.post("/api/ratio-points", headers=auth, json=payload)
    assert r.status_code in (400, 409), r.text
    assert "封印" in r.json()["detail"] or "已结批" in r.json()["detail"]
    board = client.get(
        f"/api/ratio-points?shift_id={sealed_ratio['shift_id']}", headers=auth
    ).json()
    assert len(board["points"]) == 1


def test_formal_ratio_unchanged_after_sealed_edit_attempts(client, auth, sealed_ratio):
    """结批后正式配比栏无批准不得变：多次尝试后正式行仍是封印快照。"""
    for mix in (MIX_V2, MIX_V1):
        _patch(client, auth, sealed_ratio["point_id"], mix)
    detail = client.get(f"/api/ratio-points/{sealed_ratio['point_id']}", headers=auth).json()
    formal = detail["point"]
    assert formal["formal"] == 1
    assert formal["version"] == 1
    assert formal["sealed"] == 1


def test_viewer_cannot_edit_ratio(client, open_ratio):
    r = client.post("/api/login", json={"login_name": "viewer", "password": "peat-demo"})
    h = {"Authorization": f"Bearer {r.json()['token']}"}
    payload = dict(MIX_V2)
    payload["expected_version"] = 1
    payload["reason"] = "巡察试改"
    resp = client.patch(f"/api/ratio-points/{open_ratio['point_id']}", headers=h, json=payload)
    assert resp.status_code in (401, 403)
