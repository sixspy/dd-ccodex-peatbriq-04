"""压砖结批与热值出证写口互斥。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from backend import store


def _trace(conn, lock_name: str, actor: str, outcome: str, now: datetime) -> None:
    conn.execute(
        "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
        (lock_name, actor, outcome, now.isoformat()),
    )
    conn.commit()


def acquire(conn, lock_name: str, actor: str, ttl_seconds: int = 120) -> dict:
    """原子抢占：同一名额同一时刻只有一名持锁人，落败方只留痕迹。

    用条件 UPDATE / INSERT OR IGNORE 而不是「先读后写」，避免两名工班在并发首抢时
    都判断锁为空、都写入抢占成功（双成）。
    """
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(seconds=ttl_seconds)).isoformat()

    # 已有持锁行：仅当「仍是本人」或「已过 TTL 可抢占」时原子续持/易主。
    cur = conn.execute(
        """
        UPDATE mutex_holders
        SET holder=?, generation=generation+1, expires_at=?
        WHERE lock_name=? AND (holder=? OR expires_at <= ?)
        """,
        (actor, expires, lock_name, actor, now.isoformat()),
    )
    if cur.rowcount:
        conn.commit()
        won = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
        _trace(conn, lock_name, actor, "won", now)
        return dict(won)

    # 无持锁行（或首抢时被他人抢先）：尝试独占插入。
    ins = conn.execute(
        """
        INSERT OR IGNORE INTO mutex_holders(lock_name, holder, generation, expires_at)
        VALUES (?,?,1,?)
        """,
        (lock_name, actor, expires),
    )
    conn.commit()
    if ins.rowcount == 1:
        won = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
        _trace(conn, lock_name, actor, "won", now)
        return dict(won)

    _trace(conn, lock_name, actor, "lost", now)
    raise HTTPException(status_code=409, detail="互斥锁被占用")


def release(conn, lock_name: str, actor: str) -> dict:
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
    if not held:
        return {"ok": True}
    if held["holder"] != actor:
        raise HTTPException(status_code=403, detail="非持锁人")
    conn.execute("DELETE FROM mutex_holders WHERE lock_name=?", (lock_name,))
    conn.commit()
    return {"ok": True}


def require_holder(conn, lock_name: str, actor: str) -> dict:
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
    if not held or held["holder"] != actor:
        raise HTTPException(status_code=409, detail="未持锁不得写正式行")
    return held


def list_state(conn) -> dict:
    return {
        "holders": store.fetchall(conn, "SELECT * FROM mutex_holders"),
        "traces": store.fetchall(
            conn, "SELECT * FROM mutex_traces ORDER BY id DESC LIMIT 80"
        ),
    }