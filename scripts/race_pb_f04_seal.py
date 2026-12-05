"""race_pb_f04_seal · 结批配比锁争用演练（双人改点 + 结批/改点交错）。

用法（本机）：
    python scripts/race_pb_f04_seal.py [--rounds 20] [--workers 2]

对每个临时库执行若干轮：
  1. 建未结批机次与一个配比点 v1；
  2. 两名写手同时提交改点（期望版本 v1），校验恰好一成一败；
  3. 一名结批手与一名改点手交错，校验结批后手改必定失败且不落新版本。

退出码 0 表示所有轮次均满足单胜/封印口径。
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import HTTPException  # noqa: E402

from backend import (  # noqa: E402
    dry_flow,
    identity,
    press_batch_flow,
    ratio_flow,
    store,
)

MIX_V2 = {"peat_pct": 60.0, "sand_pct": 32.0, "binder_pct": 8.0, "moisture_target_pct": 26.0}
MIX_V3 = {"peat_pct": 58.0, "sand_pct": 34.0, "binder_pct": 8.0, "moisture_target_pct": 27.0}


def _seed_shift(db: Path, code: str) -> tuple[int, int]:
    conn = store.bootstrap(db)
    identity.ensure_demo_staff(conn)
    pit = store.fetchone(conn, "SELECT * FROM cut_pits WHERE cleared=1 ORDER BY id")
    ledger = store.fetchone(conn, "SELECT * FROM cut_ledgers WHERE pit_id=? ORDER BY id", (pit["id"],))
    rack = dry_flow.open_rack(
        conn,
        rack_code=f"DR-{code}",
        drying_mode="棚内翻晒",
        ledger_ids=[ledger["id"]],
        note="race",
        actor="briquer",
    )
    dry_flow.capture_moisture(
        conn, rack_id=rack["id"], moisture_pct=24.5, use_stub=False, actor="briquer"
    )
    dry_flow.close_rack(conn, rack["id"], "briquer")
    shift = press_batch_flow.open_shift(
        conn,
        shift_code=f"SH-{code}",
        machine_id=1,
        rack_ids=[rack["id"]],
        brick_plan=300,
        note="race",
        actor="briquer",
    )
    press_batch_flow.record_bricks(conn, shift["id"], 320, "briquer")
    point = ratio_flow.create_ratio_point(
        conn,
        shift_id=shift["id"],
        point_code=f"RP-{code}-1",
        label="race",
        proportions={"peat_pct": 62.0, "sand_pct": 30.0, "binder_pct": 8.0, "moisture_target_pct": 28.0},
        actor="briquer",
    )
    sid, pid = shift["id"], point["id"]
    conn.close()
    return sid, pid


def _run_pair(db: Path, fn_a, fn_b) -> tuple[str, str]:
    barrier = threading.Barrier(2)
    results: dict[str, str] = {}

    def wrap(name, fn):
        conn = store.open_db(db)
        try:
            barrier.wait(timeout=10)
            fn(conn)
            results[name] = "ok"
        except HTTPException as e:
            results[name] = str(e.status_code)
        except Exception as e:  # noqa: BLE001 - 演练诊断
            results[name] = f"{type(e).__name__}:{e}"
        finally:
            conn.close()

    ta = threading.Thread(target=wrap, args=("a", fn_a))
    tb = threading.Thread(target=wrap, args=("b", fn_b))
    ta.start()
    tb.start()
    ta.join(timeout=20)
    tb.join(timeout=20)
    if ta.is_alive() or tb.is_alive():
        return "hang", "hang"
    return results.get("a", "?"), results.get("b", "?")


def _change(pid, mix, actor):
    def fn(conn):
        ratio_flow.change_ratio_point(
            conn,
            point_id=pid,
            proportions=mix,
            reason=f"{actor} 改点",
            actor=actor,
            expected_version=1,
        )

    return fn


def _seal(sid, actor):
    def fn(conn):
        press_batch_flow.close_batch(conn, sid, actor)

    return fn


def main() -> int:
    ap = argparse.ArgumentParser(description="结批配比锁争用演练")
    ap.add_argument("--rounds", type=int, default=10)
    args = ap.parse_args()

    failures = 0
    for rnd in range(1, args.rounds + 1):
        with tempfile.TemporaryDirectory(prefix="pb_f04_race_") as tmp:
            db = Path(tmp) / "race.db"
            sid, pid = _seed_shift(db, f"R{rnd}")

            # 1) 双人改点：应恰好一成一败。
            a, b = _run_pair(db, _change(pid, MIX_V2, "briquer"), _change(pid, MIX_V3, "briquer2"))
            ok_race = sorted([a, b]) == ["409", "ok"]
            print(f"round {rnd:02d} 双人改点  a={a:>4} b={b:>4}  {'PASS' if ok_race else 'FAIL'}")
            if not ok_race:
                failures += 1
                continue

            # 2) 结批与改点交错：两者共享「结批配比锁」，先到者胜。
            #    若改点先落库，它发生在封印之前，属合法改动，会被随后的结批一并封印；
            #    若结批先落库，改点必须在服务端直接失败且不落新版本。
            sid2, pid2 = _seed_shift(db, f"S{rnd}")
            a, b = _run_pair(db, _seal(sid2, "briquer"), _change(pid2, MIX_V2, "briquer2"))

            # 决定性校验：两人收敛之后，再手改一次必须失败且不落新版本。
            conn = store.open_db(db)
            try:
                _change(pid2, MIX_V3, "briquer2")(conn)
                post_edit_status = "ok"
            except HTTPException as e:
                post_edit_status = str(e.status_code)
            except Exception as e:  # noqa: BLE001
                post_edit_status = f"{type(e).__name__}:{e}"
            finally:
                conn.close()

            conn = store.open_db(db)
            try:
                shift = press_batch_flow.get_shift(conn, sid2)
                point = ratio_flow.get_point(conn, pid2)
                versions = store.fetchall(
                    conn,
                    "SELECT version, formal, sealed FROM ratio_points"
                    " WHERE shift_id=? AND point_code=? ORDER BY version",
                    (sid2, point["point_code"]),
                )
            finally:
                conn.close()

            sealed = bool(shift and shift.get("batched"))
            formal_rows = [v for v in versions if v["formal"] == 1]
            # 结批成功口径：配比点封印、正式栏唯一、且最新正式行就是被封印行；
            # 收敛后的手改必须失败。争用中改点先行时它发生在封印之前，会被结批一并封印。
            ok = (
                sealed
                and len(formal_rows) == 1
                and formal_rows[0]["sealed"] == 1
                and not point["editable"]
                and post_edit_status != "ok"
            )
            print(
                f"round {rnd:02d} 结批/改点 a={a[:10]:>10} b={b[:10]:>10}  "
                f"结批={'是' if sealed else '否'} 版本={len(versions)} "
                f"正式={len(formal_rows)} 收敛后手改={post_edit_status[:10]}  "
                f"{'PASS' if ok else 'FAIL'}"
            )
            if not ok:
                failures += 1

    print(f"--- rounds={args.rounds} failures={failures}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
