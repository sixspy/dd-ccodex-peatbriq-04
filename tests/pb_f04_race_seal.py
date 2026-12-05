"""pb_f04 · 争用红：双人同时改同一配比点，两边都成功（双成）。

争用面「结批配比锁」：同一机次同一时刻只允许一名工长改写配比点；
落败者只留互斥痕迹，不得落新版本。
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException

from backend import mutex, ratio_flow, store

MIX_V2 = {
    "peat_pct": 60.0,
    "sand_pct": 32.0,
    "binder_pct": 8.0,
    "moisture_target_pct": 26.0,
}
MIX_V3 = {
    "peat_pct": 58.0,
    "sand_pct": 34.0,
    "binder_pct": 8.0,
    "moisture_target_pct": 27.0,
}


def _db_path() -> Path:
    return Path(os.environ["PEATBRIQ_DB"])


def test_two_concurrent_edits_single_winner(client, auth, auth2, open_ratio):
    point_id = open_ratio["point_id"]
    barrier = threading.Barrier(2)
    results: dict[str, object] = {}

    def worker(name: str, mix: dict) -> None:
        conn = store.open_db(_db_path())
        try:
            barrier.wait(timeout=5)
            ratio_flow.change_ratio_point(
                conn,
                point_id=point_id,
                proportions=mix,
                reason=f"{name} 改点",
                actor=name,
                expected_version=1,
            )
            results[name] = "ok"
        except HTTPException as e:
            results[name] = e.status_code
        except Exception as e:  # pragma: no cover - 诊断用
            results[name] = f"{type(e).__name__}:{e}"
        finally:
            conn.close()

    t1 = threading.Thread(target=worker, args=("briquer", MIX_V2))
    t2 = threading.Thread(target=worker, args=("briquer2", MIX_V3))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert not t1.is_alive() and not t2.is_alive(), "竞态线程未收敛"
    assert sorted(str(v) for v in results.values()) == ["409", "ok"], results

    detail = client.get(f"/api/ratio-points/{point_id}", headers=auth).json()
    formal = detail["point"]
    assert formal["version"] == 2
    versions = [v["version"] for v in detail["versions"]]
    assert versions == [1, 2]
    assert sum(1 for v in detail["versions"] if v["formal"] == 1) == 1


def test_ratio_change_loses_to_held_seal_lock(client, auth, open_ratio):
    """另一工班已持结批配比锁时，手改点落败并留互斥痕迹。"""
    lock_name = f"ratio:{open_ratio['shift_id']}"
    holder = store.open_db(_db_path())
    try:
        mutex.acquire(holder, lock_name, "briquer2")
        r = client.patch(
            f"/api/ratio-points/{open_ratio['point_id']}",
            headers=auth,
            json={**MIX_V2, "expected_version": 1, "reason": "对方持锁时手改"},
        )
        assert r.status_code == 409, r.text
        assert "锁" in r.json()["detail"]
    finally:
        mutex.release(holder, lock_name, "briquer2")
        holder.close()

    traces = client.get("/api/mutex", headers=auth).json()["traces"]
    lost = [t for t in traces if t["lock_name"] == lock_name and t["outcome"] == "lost"]
    assert lost, traces
    detail = client.get(f"/api/ratio-points/{open_ratio['point_id']}", headers=auth).json()
    assert [v["version"] for v in detail["versions"]] == [1]


def test_both_actors_rejected_after_seal(client, auth, auth2, sealed_ratio):
    for h in (auth, auth2):
        r = client.patch(
            f"/api/ratio-points/{sealed_ratio['point_id']}",
            headers=h,
            json={**MIX_V3, "expected_version": 1, "reason": "结批后双人试改"},
        )
        assert r.status_code in (400, 409), r.text
    detail = client.get(f"/api/ratio-points/{sealed_ratio['point_id']}", headers=auth).json()
    assert [v["version"] for v in detail["versions"]] == [1]


def test_stale_version_loses_even_without_overlap(client, auth, auth2, open_ratio):
    """先改成功者落 v2；后到者仍拿 v1 期望版本时必须落败，不得叠 v3。"""
    first = client.patch(
        f"/api/ratio-points/{open_ratio['point_id']}",
        headers=auth,
        json={**MIX_V2, "expected_version": 1, "reason": "先到改点"},
    )
    assert first.status_code == 200, first.text
    second = client.patch(
        f"/api/ratio-points/{open_ratio['point_id']}",
        headers=auth2,
        json={**MIX_V3, "expected_version": 1, "reason": "后到旧版本"},
    )
    assert second.status_code == 409, second.text
    assert "版本" in second.json()["detail"]
    detail = client.get(f"/api/ratio-points/{open_ratio['point_id']}", headers=auth).json()
    assert [v["version"] for v in detail["versions"]] == [1, 2]
