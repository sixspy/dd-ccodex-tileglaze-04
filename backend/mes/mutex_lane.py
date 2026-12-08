"""装车/喷釉位/釉方点争用痕（只读列出 + 争用车道裁决）。

tileglaze-04 为「两支铅笔同时改 GZ-Amber-12」补齐釉方点车道：
:func:`contend_point_edit` 用 ``lane_claims`` 的 ``UNIQUE(lock_name, round)``
原子认领裁决胜方，败方写 ``mutex_marks(winner, loser)``——
互斥车道必须给败方留痕，而不是让第二个请求静默丢失。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any, Callable


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def point_lock_name(car_no: str, cell: str) -> str:
    """釉方点车道名：按窑车 + 釉方格（当前釉号）标识同一格。"""
    return f"recipe-point:{car_no}:{cell}"


def record_race(
    conn: sqlite3.Connection, lock_name: str, winner: str, loser: str
) -> dict[str, Any]:
    conn.execute(
        """INSERT INTO mutex_marks(lock_name, winner, loser, created_at)
        VALUES (?,?,?,?)""",
        (lock_name, winner, loser, _now()),
    )
    conn.commit()
    return {"lock": lock_name, "winner": winner, "loser": loser, "recorded": True}


def contend_point_edit(
    conn: sqlite3.Connection,
    *,
    lock_name: str,
    round_id: str,
    contender: str,
    apply: Callable[[sqlite3.Connection], Any] | None = None,
) -> dict[str, Any]:
    """同一车道同一轮的釉方改写争用裁决。

    - 两个竞争者以各自连接/线程调用，共享 ``round_id``；
    - ``BEGIN IMMEDIATE`` 串行化写事务，首个 ``lane_claims`` 插入者为胜方，
      在同一事务内执行 ``apply(conn)``（通常是釉方点改写）后提交；
    - 认领冲突者为败方：读得胜方，写一条 ``mutex_marks`` 败方痕后提交，
      返回 ``outcome='loser'`` 的结构化结果，绝不执行 ``apply``；
    - 任一步异常回滚并抛出（由调用方映射 HTTP 错误）。
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        try:
            conn.execute(
                """INSERT INTO lane_claims(lock_name, round, winner, claimed_at)
                   VALUES (?,?,?,?)""",
                (lock_name, round_id, contender, _now()),
            )
            claimed = True
        except sqlite3.IntegrityError:
            claimed = False

        if claimed:
            applied = apply(conn) if apply is not None else None
            conn.commit()
            return {
                "ok": True,
                "outcome": "winner",
                "lock": lock_name,
                "round": round_id,
                "winner": contender,
                "loser": None,
                "recorded": True,
                "applied": applied,
            }

        row = conn.execute(
            "SELECT winner FROM lane_claims WHERE lock_name=? AND round=?",
            (lock_name, round_id),
        ).fetchone()
        winner = row["winner"] if row is not None else "unknown"
        conn.execute(
            """INSERT INTO mutex_marks(lock_name, winner, loser, created_at)
               VALUES (?,?,?,?)""",
            (lock_name, winner, contender, _now()),
        )
        conn.commit()
        return {
            "ok": False,
            "outcome": "loser",
            "lock": lock_name,
            "round": round_id,
            "winner": winner,
            "loser": contender,
            "recorded": True,
            "applied": None,
        }
    except Exception:
        conn.rollback()
        raise


def list_claims(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    cur = conn.execute(
        "SELECT * FROM lane_claims ORDER BY id DESC LIMIT ?", (limit,)
    )
    return [dict(r) for r in cur.fetchall()]


def recent(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    cur = conn.execute(
        "SELECT * FROM mutex_marks ORDER BY id DESC LIMIT ?", (limit,)
    )
    return [dict(r) for r in cur.fetchall()]


def locks_for_car(conn: sqlite3.Connection, car_no: str) -> list[dict[str, Any]]:
    like = f"%{car_no}%"
    cur = conn.execute(
        "SELECT * FROM mutex_marks WHERE lock_name LIKE ? ORDER BY id DESC LIMIT 20",
        (like,),
    )
    return [dict(r) for r in cur.fetchall()]


def locks_for_booth(conn: sqlite3.Connection, booth: str) -> list[dict[str, Any]]:
    like = f"%{booth}%"
    cur = conn.execute(
        "SELECT * FROM mutex_marks WHERE lock_name LIKE ? ORDER BY id DESC LIMIT 20",
        (like,),
    )
    return [dict(r) for r in cur.fetchall()]