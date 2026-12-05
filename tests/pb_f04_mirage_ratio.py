"""pb_f04 · 乙红：配比页把已结批机次刷成可改（无锁态海市蜃楼）。

配比页与配比看板须以服务端封印态为准：已结批机次的配比点为只读快照，
页面不得渲染可提交的手改表单；未结批机次才可改。
"""
from __future__ import annotations

MIX_V2 = {
    "peat_pct": 60.0,
    "sand_pct": 32.0,
    "binder_pct": 8.0,
    "moisture_target_pct": 26.0,
}


def test_ratio_page_served_and_declares_readonly_rule(client):
    r = client.get("/ratio.html")
    assert r.status_code == 200, r.text
    body = r.text
    assert 'data-page="ratio"' in body
    assert "结批后" in body and "只读" in body


def test_ratio_page_script_route_exists(client):
    r = client.get("/assets/app.js")
    assert r.status_code == 200
    body = r.text
    assert "renderRatio" in body
    assert "ratio" in body
    # 配比页须按服务端 editable 标记决定是否渲染手改控件。
    assert "editable" in body


def test_ratio_board_marks_unsealed_editable(client, auth, open_ratio):
    r = client.get(f"/api/ratio-points?shift_id={open_ratio['shift_id']}", headers=auth)
    assert r.status_code == 200, r.text
    board = r.json()
    point = board["points"][0]
    assert point["sealed"] == 0
    assert point["editable"] is True


def test_ratio_board_marks_sealed_readonly(client, auth, sealed_ratio):
    r = client.get(f"/api/ratio-points?shift_id={sealed_ratio['shift_id']}", headers=auth)
    assert r.status_code == 200, r.text
    board = r.json()
    point = board["points"][0]
    assert point["sealed"] == 1
    assert point["editable"] is False
    assert "结批" in point["lock_reason"]
    assert point["seal_token"] == sealed_ratio["batch"]["batch_token"]
    assert MIX_V2["peat_pct"] != float(point["peat_pct"])


def test_ratio_detail_marks_sealed_readonly(client, auth, sealed_ratio):
    r = client.get(f"/api/ratio-points/{sealed_ratio['point_id']}", headers=auth)
    assert r.status_code == 200, r.text
    detail = r.json()
    point = detail["point"]
    assert point["editable"] is False
    assert point["sealed"] == 1
    assert detail["can_edit"] is False


def test_dashboard_reports_sealed_ratio_surface(client, auth, sealed_ratio):
    dash = client.get("/api/dashboard", headers=auth).json()
    assert "ratio" in dash
    assert dash["ratio"]["sealed_count"] >= 1
    assert dash["ratio"]["editable_count"] == 0
