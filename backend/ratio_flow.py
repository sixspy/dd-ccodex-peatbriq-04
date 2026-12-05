"""压砖配比点：版本化改写与结批封印只读快照。

主链路「机次结批后禁手改压砖配比点」按甲写法落地：
结批时在结批事务内把当时正式配比点连同只读快照一并封印；
封印后任何手改请求在服务端直接失败，且不落新版本。
未封印时改写走「结批配比锁」+ 期望版本双闸，同一时刻只有一个工班能落新版本。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import HTTPException

from backend import store
from backend import press_batch_flow
from backend.mutex import acquire, release, require_holder
from backend.policy import PolicyError, assert_ratio_editable

PROPORTION_KEYS = ("peat_pct", "sand_pct", "binder_pct", "moisture_target_pct")


def ratio_lock_name(shift_id: int) -> str:
    return f"ratio:{shift_id}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check_proportions(p: dict) -> None:
    missing = [k for k in PROPORTION_KEYS if p.get(k) is None]
    if missing:
        raise PolicyError("配比点缺项：" + "、".join(missing))
    for k in PROPORTION_KEYS:
        val = float(p[k])
        if val < 0:
            raise PolicyError("配比占比不得为负")
    total = sum(float(p[k]) for k in ("peat_pct", "sand_pct", "binder_pct"))
    if abs(total - 100.0) > 0.2:
        raise PolicyError(f"泥炭/砂/粘结剂须合计 100%，当前 {total:.2f}%")


def _attach_state(row: dict) -> dict:
    # 可改性以机次结批态（权威封印态）为准，而非单行 sealed 标志：
    # 结批前被替换掉的历史版本 sealed=0，但机次已结批后同样不可再改。
    shift_sealed = bool(row.get("batched"))
    row["editable"] = not shift_sealed
    if shift_sealed:
        token = row.get("seal_token") or row.get("shift_batch_token") or "—"
        row["lock_reason"] = f"机次已结批封印 {token}，配比点为只读快照"
    else:
        row["lock_reason"] = ""
    for k in PROPORTION_KEYS:
        if row.get(k) is not None:
            row[k] = round(float(row[k]), 3)
    return row


def list_points(conn, shift_id: int | None = None) -> list[dict]:
    sql = """
        SELECT r.*, s.shift_code, s.batched
        FROM ratio_points r
        JOIN press_shifts s ON s.id=r.shift_id
    """
    args: tuple = ()
    if shift_id is not None:
        sql += " WHERE r.shift_id=?"
        args = (shift_id,)
    sql += " ORDER BY r.shift_id DESC, r.point_code, r.version"
    return [_attach_state(dict(r)) for r in store.fetchall(conn, sql, args)]


def get_point(conn, point_id: int) -> dict | None:
    row = store.fetchone(
        conn,
        """
        SELECT r.*, s.shift_code, s.batched, s.batch_token AS shift_batch_token
        FROM ratio_points r
        JOIN press_shifts s ON s.id=r.shift_id
        WHERE r.id=?
        """,
        (point_id,),
    )
    return _attach_state(dict(row)) if row else None


def ratio_detail(conn, point_id: int) -> dict:
    point = get_point(conn, point_id)
    if not point:
        raise LookupError("配比点不存在")
    versions = store.fetchall(
        conn,
        """
        SELECT r.*, s.batched, s.batch_token AS shift_batch_token
        FROM ratio_points r
        JOIN press_shifts s ON s.id=r.shift_id
        WHERE r.shift_id=? AND r.point_code=? ORDER BY r.version
        """,
        (point["shift_id"], point["point_code"]),
    )
    seal = store.fetchone(
        conn, "SELECT * FROM ratio_seal_snapshots WHERE shift_id=?", (point["shift_id"],)
    )
    sealed = bool(point.get("batched"))
    latest = _attach_state(dict(versions[-1]))
    return {
        "point": latest,
        "versions": [_attach_state(dict(v)) for v in versions],
        "can_edit": not sealed,
        "seal": dict(seal) if seal else None,
        "shift": {
            "id": point["shift_id"],
            "shift_code": point["shift_code"],
            "batched": point["batched"],
            "batch_token": point["shift_batch_token"],
        },
    }


def list_seals(conn) -> list[dict]:
    rows = store.fetchall(
        conn,
        """
        SELECT k.*, s.shift_code
        FROM ratio_seal_snapshots k
        JOIN press_shifts s ON s.id=k.shift_id
        ORDER BY k.id DESC
        """,
    )
    for row in rows:
        try:
            row["points"] = json.loads(row["payload"])
        except (TypeError, ValueError):
            row["points"] = []
        row["readonly"] = True
    return rows


def ratio_board(conn) -> dict:
    points = list_points(conn)
    sealed_points = sum(1 for p in points if not p.get("editable"))
    editable_points = sum(1 for p in points if p.get("editable"))
    return {
        "point_total": len(points),
        "sealed_count": sealed_points,
        "editable_count": editable_points,
        "shift_count": len({p["shift_id"] for p in points}),
        "recent": points[:12],
    }


def create_ratio_point(
    conn,
    *,
    shift_id: int,
    point_code: str,
    label: str,
    proportions: dict,
    actor: str,
) -> dict:
    shift = press_batch_flow.get_shift(conn, shift_id)
    if not shift:
        raise LookupError("机次不存在")
    assert_ratio_editable(shift)
    _check_proportions(proportions)
    exists = store.fetchone(
        conn,
        "SELECT id FROM ratio_points WHERE shift_id=? AND point_code=?",
        (shift_id, point_code),
    )
    if exists:
        raise PolicyError("该机次下配比点编号已存在")
    lock_name = ratio_lock_name(shift_id)
    acquire(conn, lock_name, actor)
    try:
        require_holder(conn, lock_name, actor)
        # 锁内重读封印态：防止新建配比点与结批交错穿透。
        assert_ratio_editable(press_batch_flow.get_shift(conn, shift_id))
        now = _now()
        cur = conn.execute(
            """INSERT INTO ratio_points(
                 shift_id, point_code, label, version, supersedes_id, superseded_by, formal,
                 peat_pct, sand_pct, binder_pct, moisture_target_pct,
                 sealed, seal_token, sealed_at, status, reason, operator, created_at
               ) VALUES (?,?,?,1,NULL,NULL,1,?,?,?,?,0,'','','生效',?,?,?)""",
            (
                shift_id,
                point_code,
                label,
                float(proportions["peat_pct"]),
                float(proportions["sand_pct"]),
                float(proportions["binder_pct"]),
                float(proportions["moisture_target_pct"]),
                "初设",
                actor,
                now,
            ),
        )
        pid = cur.lastrowid
        store.write_journal(
            conn,
            actor,
            "ratio.create",
            f"ratio:{pid}",
            {"shift_id": shift_id, "point_code": point_code, "version": 1},
        )
        conn.commit()
        return get_point(conn, pid)
    except BaseException:
        conn.rollback()
        raise
    finally:
        release(conn, lock_name, actor)


def change_ratio_point(
    conn,
    *,
    point_id: int,
    proportions: dict,
    reason: str,
    actor: str,
    expected_version: int | None = None,
) -> dict:
    point = get_point(conn, point_id)
    if not point:
        raise LookupError("配比点不存在")
    shift = press_batch_flow.get_shift(conn, point["shift_id"])
    # 封印后手改：服务端直接失败，且不落新版本。
    assert_ratio_editable(shift)
    _check_proportions(proportions)
    if not reason.strip():
        raise PolicyError("手改配比点须写明原因")

    lock_name = ratio_lock_name(point["shift_id"])
    acquire(conn, lock_name, actor)
    try:
        require_holder(conn, lock_name, actor)

        # 锁内重读封印态：结批与改点共用「结批配比锁」，先到者胜；
        # 若结批已先落库，此处直接失败且不落新版本。
        latest_shift = press_batch_flow.get_shift(conn, point["shift_id"])
        assert_ratio_editable(latest_shift)

        siblings = store.fetchall(
            conn,
            "SELECT * FROM ratio_points WHERE shift_id=? AND point_code=? ORDER BY version",
            (point["shift_id"], point["point_code"]),
        )
        formal = siblings[-1]
        if expected_version is not None and int(formal["version"]) != int(expected_version):
            raise HTTPException(
                status_code=409,
                detail=f"配比点版本已推进（当前 v{formal['version']}），改点落败",
            )

        new_version = int(formal["version"]) + 1
        now = _now()
        conn.execute(
            "UPDATE ratio_points SET formal=0, superseded_by=? WHERE id=?",
            ("pending", formal["id"]),
        )
        cur = conn.execute(
            """INSERT INTO ratio_points(
                 shift_id, point_code, label, version, supersedes_id, superseded_by, formal,
                 peat_pct, sand_pct, binder_pct, moisture_target_pct,
                 sealed, seal_token, sealed_at, status, reason, operator, created_at
               ) VALUES (?,?,?,?,?,NULL,1,?,?,?,?,0,'','','生效',?,?,?)""",
            (
                formal["shift_id"],
                formal["point_code"],
                formal["label"],
                new_version,
                formal["id"],
                float(proportions["peat_pct"]),
                float(proportions["sand_pct"]),
                float(proportions["binder_pct"]),
                float(proportions["moisture_target_pct"]),
                reason.strip(),
                actor,
                now,
            ),
        )
        new_id = cur.lastrowid
        conn.execute(
            "UPDATE ratio_points SET superseded_by=? WHERE id=?", (new_id, formal["id"])
        )
        store.write_journal(
            conn,
            actor,
            "ratio.change",
            f"ratio:{new_id}",
            {
                "point_id": point_id,
                "from_version": formal["version"],
                "to_version": new_version,
                "reason": reason.strip(),
            },
        )
        conn.commit()
        return get_point(conn, new_id)
    except BaseException:
        conn.rollback()
        raise
    finally:
        release(conn, lock_name, actor)


def seal_shift_ratios(conn, *, shift_id: int, batch_token: str, actor: str, now: str) -> dict:
    """结批事务内调用：正式配比点连只读快照一并封印。调用方负责 commit。"""
    formal_points = store.fetchall(
        conn,
        """
        SELECT * FROM ratio_points
        WHERE shift_id=? AND formal=1 AND sealed=0
        ORDER BY point_code
        """,
        (shift_id,),
    )
    for p in formal_points:
        conn.execute(
            """UPDATE ratio_points
               SET sealed=1, seal_token=?, sealed_at=?, formal=1, status='封印'
               WHERE id=?""",
            (batch_token, now, p["id"]),
        )
    payload = [
        {
            "id": p["id"],
            "point_code": p["point_code"],
            "version": p["version"],
            "peat_pct": float(p["peat_pct"]),
            "sand_pct": float(p["sand_pct"]),
            "binder_pct": float(p["binder_pct"]),
            "moisture_target_pct": float(p["moisture_target_pct"]),
            "operator": p["operator"],
        }
        for p in formal_points
    ]
    conn.execute(
        """INSERT INTO ratio_seal_snapshots(
             shift_id, batch_token, sealed_at, point_count, payload, operator, created_at
           ) VALUES (?,?,?,?,?,?,?)""",
        (
            shift_id,
            batch_token,
            now,
            len(payload),
            json.dumps(payload, ensure_ascii=False),
            actor,
            now,
        ),
    )
    return {"point_count": len(payload), "batch_token": batch_token, "points": payload}
