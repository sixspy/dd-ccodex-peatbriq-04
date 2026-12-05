"""测试夹具：独立临时库；pb_f04 结批配比封印夹具。"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "test_peatbriq.db"
    monkeypatch.setenv("PEATBRIQ_DB", str(db_path))
    import app as app_mod
    import backend.identity as identity

    app_mod._CONN = None
    identity._TOKENS.clear()
    with TestClient(app_mod.app) as c:
        yield c
    app_mod._CONN = None
    identity._TOKENS.clear()


def _login(client, name: str) -> dict:
    r = client.post("/api/login", json={"login_name": name, "password": "peat-demo"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture()
def auth(client):
    return _login(client, "briquer")


@pytest.fixture()
def auth2(client):
    return _login(client, "briquer2")


def _prep_stubs(client, auth):
    assert (
        client.patch(
            "/api/stubs/moisture", headers=auth, json={"linked": True, "last_pct": 24.5}
        ).status_code
        == 200
    )
    assert (
        client.patch(
            "/api/stubs/calorimeter", headers=auth, json={"linked": True, "last_mj_kg": 19.2}
        ).status_code
        == 200
    )


@pytest.fixture()
def prep_shift(client, auth):
    """建一条可结批的压砖机次，返回其 id 与关联架次。"""

    def build(code: str) -> dict:
        _prep_stubs(client, auth)
        ledger = client.post(
            "/api/ledgers",
            headers=auth,
            json={
                "ledger_code": f"CL-{code}",
                "pit_id": 2,
                "wet_tons": 12.0,
                "fibre_grade": "藓丘",
            },
        )
        assert ledger.status_code == 200, ledger.text
        rack = client.post(
            "/api/racks",
            headers=auth,
            json={
                "rack_code": f"DR-{code}",
                "drying_mode": "棚内翻晒",
                "ledger_ids": [ledger.json()["id"]],
                "note": "fixture",
            },
        )
        assert rack.status_code == 200, rack.text
        assert (
            client.post(
                "/api/dry-readings",
                headers=auth,
                json={"rack_id": rack.json()["id"], "use_stub": True},
            ).status_code
            == 200
        )
        assert client.post(f"/api/racks/{rack.json()['id']}/close", headers=auth).status_code == 200
        shift = client.post(
            "/api/shifts",
            headers=auth,
            json={
                "shift_code": f"SH-{code}",
                "machine_id": 1,
                "rack_ids": [rack.json()["id"]],
                "brick_plan": 300,
                "note": "fixture",
            },
        )
        assert shift.status_code == 200, shift.text
        sid = shift.json()["id"]
        assert (
            client.patch(
                f"/api/shifts/{sid}/bricks", headers=auth, json={"brick_count": 320}
            ).status_code
            == 200
        )
        return {"shift_id": sid, "rack_id": rack.json()["id"], "code": code}

    return build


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


@pytest.fixture()
def open_ratio(client, auth, prep_shift):
    """未结批机次 + 一个已生效配比点（formal 甲）。"""
    info = prep_shift("RATIO")
    body = dict(MIX_V1)
    body.update(
        {
            "shift_id": info["shift_id"],
            "point_code": "RP-RATIO-1",
            "label": "压砖配比点甲",
        }
    )
    r = client.post("/api/ratio-points", headers=auth, json=body)
    assert r.status_code == 200, r.text
    sid = info["shift_id"]
    point = r.json()["point"]
    info.update({"point": point, "point_id": point["id"]})
    return info


@pytest.fixture()
def sealed_ratio(client, auth, open_ratio):
    """结批封印后的配比点。"""
    r = client.post(f"/api/shifts/{open_ratio['shift_id']}/batch", headers=auth)
    assert r.status_code == 200, r.text
    detail = client.get(f"/api/ratio-points/{open_ratio['point_id']}", headers=auth)
    assert detail.status_code == 200, detail.text
    open_ratio.update({"detail": detail.json(), "batch": r.json()})
    return open_ratio
