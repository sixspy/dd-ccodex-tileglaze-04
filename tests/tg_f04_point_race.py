"""tileglaze-04 · 争用失败测（pytest 见红为门）。

题面场景：两支铅笔（铅笔-甲 / 铅笔-乙）几乎同时把 K-08 釉方格
GZ-Amber-12 擦改成各自的色号。互斥车道服务（backend.mes.mutex_lane）
必须：
- 对同一车道（recipe-point:K-08:GZ-Amber-12）同一轮争用只放行一个胜方；
- 败方拿到结构化 loser 结果，并且 mutex_marks 留下
  (lock_name, winner, loser) 败方痕——现状是空桩/被动记录，没留下败方；
- 败方的色号绝不落正式釉方点，最终值等于胜方 proposed code；
- 不同釉方点是不同车道，可各自有胜方（与 race_tg_f04_recipe_point.py
  双请求改两个点的脚本口径一致）。

并发用真实线程 + 两条独立 SQLite 连接（与线上多请求同构），
barrier 保证两支铅笔同时落字。
"""
from __future__ import annotations

import sqlite3
import sys
import threading
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.bootstrap import db as db_mod  # noqa: E402
from backend.mes import mutex_lane, recipe_points  # noqa: E402

CAR = "K-08"
AMBER = "GZ-Amber-12"
CODE_A = "GZ-Amber-13"   # 铅笔-甲 的改笔
CODE_B = "GZ-Cobalt-09"  # 铅笔-乙 的改笔
PENCIL_A = "铅笔-甲"
PENCIL_B = "铅笔-乙"


@pytest.fixture()
def scene(tmp_path, monkeypatch):
    db_path = tmp_path / "tgf04_race.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_path)
    conn = db_mod.bootstrap()
    pid = recipe_points.add_point(conn, CAR, AMBER, "L1")["id"]
    yield {"conn": conn, "point_id": pid, "db_path": db_path}
    conn.close()


def _fresh_conn(db_path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=15000")
    return c


def _marks(db_path: Path, lock: str):
    c = _fresh_conn(db_path)
    try:
        rows = c.execute(
            "SELECT lock_name, winner, loser FROM mutex_marks WHERE lock_name=? ORDER BY id",
            (lock,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        c.close()


def _claims(db_path: Path, lock: str, round_id: str):
    c = _fresh_conn(db_path)
    try:
        rows = c.execute(
            "SELECT lock_name, round, winner FROM lane_claims WHERE lock_name=? AND round=?",
            (lock, round_id),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        c.close()


def _final_code(db_path: Path, point_id: int) -> str:
    c = _fresh_conn(db_path)
    try:
        return c.execute("SELECT glaze_pt FROM recipe_points WHERE id=?", (point_id,)).fetchone()[0]
    finally:
        c.close()


# ---------------------------------------------------------------------------
# 确定性车道协议：同一轮先到者胜，后到者败且留痕
# ---------------------------------------------------------------------------

def test_race_lane_records_loser_for_same_amber12_round(scene):
    db_path = scene["db_path"]
    pid = scene["point_id"]
    lock = mutex_lane.point_lock_name(CAR, AMBER)
    round_id = "round-deterministic-001"

    c1 = _fresh_conn(db_path)
    r1 = mutex_lane.contend_point_edit(
        c1, lock_name=lock, round_id=round_id, contender=PENCIL_A,
        apply=lambda tx: recipe_points.apply_point_update(tx, pid, CODE_A, actor=PENCIL_A),
    )
    c1.close()
    assert r1["outcome"] == "winner"
    assert r1["winner"] == PENCIL_A
    assert r1["applied"]["glaze_pt"] == CODE_A

    c2 = _fresh_conn(db_path)
    r2 = mutex_lane.contend_point_edit(
        c2, lock_name=lock, round_id=round_id, contender=PENCIL_B,
        apply=lambda tx: recipe_points.apply_point_update(tx, pid, CODE_B, actor=PENCIL_B),
    )
    c2.close()

    # 败方必须被明确告知，而不是静默成功/静默丢失
    assert r2["outcome"] == "loser"
    assert r2["ok"] is False
    assert r2["winner"] == PENCIL_A
    assert r2["loser"] == PENCIL_B
    assert r2["recorded"] is True

    # 互斥车道服务留下了败方痕
    marks = _marks(db_path, lock)
    assert len(marks) == 1
    assert marks[0] == {"lock_name": lock, "winner": PENCIL_A, "loser": PENCIL_B}
    assert len(_claims(db_path, lock, round_id)) == 1

    # 败方色号未落库；正式点是胜方的 CODE_A
    assert _final_code(db_path, pid) == CODE_A


# ---------------------------------------------------------------------------
# 真实并发：两支铅笔同时改 GZ-Amber-12
# ---------------------------------------------------------------------------

def test_race_two_pencils_concurrently_change_amber12_leaves_loser(scene):
    db_path = scene["db_path"]
    pid = scene["point_id"]
    lock = mutex_lane.point_lock_name(CAR, AMBER)
    round_id = "round-concurrent-" + uuid.uuid4().hex
    barrier = threading.Barrier(2)
    results: list[dict] = []
    errors: list[BaseException] = []

    def pencil(name: str, new_code: str) -> None:
        c = _fresh_conn(db_path)
        try:
            barrier.wait(timeout=10)
            r = mutex_lane.contend_point_edit(
                c, lock_name=lock, round_id=round_id, contender=name,
                apply=lambda tx, code=new_code: recipe_points.apply_point_update(
                    tx, pid, code, actor=name
                ),
            )
            results.append(r)
        except BaseException as exc:  # 收集线程内异常，主线程断言
            errors.append(exc)
        finally:
            c.close()

    t_a = threading.Thread(target=pencil, args=(PENCIL_A, CODE_A), name="pencil-A")
    t_b = threading.Thread(target=pencil, args=(PENCIL_B, CODE_B), name="pencil-B")
    t_a.start()
    t_b.start()
    t_a.join(timeout=30)
    t_b.join(timeout=30)
    assert not t_a.is_alive() and not t_b.is_alive()

    assert not errors, f"并发争用出现异常: {errors!r}"
    assert len(results) == 2

    winners = [r for r in results if r["outcome"] == "winner"]
    losers = [r for r in results if r["outcome"] == "loser"]
    assert len(winners) == 1, f"应恰有一个胜方，实际: {results}"
    assert len(losers) == 1, f"应恰有一个败方，实际: {results}"

    win = winners[0]
    lose = losers[0]
    assert {win["winner"], lose["loser"]} == {PENCIL_A, PENCIL_B}
    assert lose["winner"] == win["winner"]
    assert lose["recorded"] is True

    # 败方留痕落库（互斥车道服务没留下败方 = 红；现在必须有）
    marks = _marks(db_path, lock)
    assert len(marks) == 1
    assert marks[0]["winner"] == win["winner"]
    assert marks[0]["loser"] == lose["loser"]

    # 车道认领唯一
    claims = _claims(db_path, lock, round_id)
    assert len(claims) == 1
    assert claims[0]["winner"] == win["winner"]

    # 正式釉方点只接受胜方色号；败方色号不得出现
    final = _final_code(db_path, pid)
    winning_code = CODE_A if win["winner"] == PENCIL_A else CODE_B
    losing_code = CODE_B if win["winner"] == PENCIL_A else CODE_A
    assert final == winning_code
    assert final != losing_code

    # 车道痕可经只读列表按窑车查出（/api/mes/mutex 的数据源）
    conn = scene["conn"]
    recent = mutex_lane.locks_for_car(conn, CAR)
    assert any(m["winner"] == win["winner"] and m["loser"] == lose["loser"] for m in recent)


# ---------------------------------------------------------------------------
# 两个不同釉方点 = 两条车道：并发各改各的，都应有胜方（脚本双请求口径）
# ---------------------------------------------------------------------------

def test_race_two_distinct_points_use_distinct_lanes_both_win(scene):
    db_path = scene["db_path"]
    conn = scene["conn"]
    pid2 = recipe_points.add_point(conn, CAR, "GZ-Amber-22", "L1")["id"]
    lock1 = mutex_lane.point_lock_name(CAR, AMBER)
    lock2 = mutex_lane.point_lock_name(CAR, "GZ-Amber-22")
    barrier = threading.Barrier(2)
    results: list[dict] = []
    errors: list[BaseException] = []

    def edit(lock: str, pid: int, code: str, contender: str, round_id: str) -> None:
        c = _fresh_conn(db_path)
        try:
            barrier.wait(timeout=10)
            r = mutex_lane.contend_point_edit(
                c, lock_name=lock, round_id=round_id, contender=contender,
                apply=lambda tx: recipe_points.apply_point_update(tx, pid, code, actor=contender),
            )
            results.append(r)
        except BaseException as exc:
            errors.append(exc)
        finally:
            c.close()

    t1 = threading.Thread(target=edit, args=(lock1, scene["point_id"], CODE_A, "请求-点1", "round-p1"))
    t2 = threading.Thread(target=edit, args=(lock2, pid2, "GZ-Amber-23", "请求-点2", "round-p2"))
    t1.start(); t2.start(); t1.join(30); t2.join(30)
    assert not errors, errors
    assert len(results) == 2
    assert all(r["outcome"] == "winner" for r in results), results
    assert _final_code(db_path, scene["point_id"]) == CODE_A
    assert _final_code(db_path, pid2) == "GZ-Amber-23"
    # 不同车道互不产生败方痕
    assert _marks(db_path, lock1) == []
    assert _marks(db_path, lock2) == []
