"""窑车釉方点位与结批封印。

tileglaze-04 主链路「窑车结批后禁改釉方点」的甲写法落点：

- :func:`update_point_value_jia` 以 ``BEGIN IMMEDIATE`` 开启单一事务，
  封条核对（:func:`backend.mes.glaze_seal.assert_grid_writable`）与
  釉方改写在同一事务内完成；已结批即抛 ``RecipeSealedError`` 并回滚，
  正式釉方点零增零改。
- :func:`apply_point_update` 是事务内底层改写（不提交），供互斥车道
  ``contend_point_edit`` 的胜方回调在同一车道事务里调用。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.mes import glaze_seal, kiln_cars


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def list_for_car(conn: sqlite3.Connection, car_no: str) -> list[dict[str, Any]]:
    car = kiln_cars.get_car(conn, car_no)
    cur = conn.execute(
        "SELECT * FROM recipe_points WHERE car_id=? ORDER BY id", (car["id"],)
    )
    return [dict(r) for r in cur.fetchall()]


def resolve_point(
    conn: sqlite3.Connection,
    car_no: str,
    *,
    point_id: int | None = None,
    point_code: str | None = None,
) -> dict[str, Any]:
    """按 point_id 或当前釉号定位属于该窑车的釉方点。"""
    car = kiln_cars.get_car(conn, car_no)
    if point_id is not None:
        row = conn.execute(
            "SELECT * FROM recipe_points WHERE id=? AND car_id=?",
            (point_id, car["id"]),
        ).fetchone()
        if row is None:
            raise KeyError(f"釉方点#{point_id}不属于窑车{car_no}或不存在")
        return dict(row)
    if point_code is not None:
        row = conn.execute(
            "SELECT * FROM recipe_points WHERE car_id=? AND glaze_pt=?",
            (car["id"], point_code),
        ).fetchone()
        if row is None:
            raise KeyError(f"窑车{car_no}釉方格上没有釉号 {point_code}")
        return dict(row)
    raise ValueError("必须指定 point_id 或 point_code 之一")


def add_point(
    conn: sqlite3.Connection,
    car_no: str,
    glaze_pt: str,
    line_code: str,
) -> dict[str, Any]:
    car = kiln_cars.get_car(conn, car_no)
    # 甲口径：结批封条有效时，正式釉方格连新增点也拒绝（正式点零增）。
    glaze_seal.assert_grid_writable(conn, car_no)
    conn.execute(
        """INSERT INTO recipe_points(car_id, glaze_pt, line_code, sealed)
        VALUES (?,?,?,0)""",
        (car["id"], glaze_pt, line_code),
    )
    conn.commit()
    pts = list_for_car(conn, car_no)
    return pts[-1]


def apply_point_update(
    conn: sqlite3.Connection,
    point_id: int,
    new_glaze_pt: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """在调用方事务内改写釉方点（不提交）。

    封条闸与 UPDATE 同事务：调用方须已开启 ``BEGIN IMMEDIATE``
    （甲通道直接用 :func:`update_point_value_jia`；车道通道由
    ``mutex_lane.contend_point_edit`` 开事务并把本函数作为胜方回调）。
    """
    row = conn.execute("SELECT * FROM recipe_points WHERE id=?", (point_id,)).fetchone()
    if row is None:
        raise KeyError(f"釉方点#{point_id}不存在")
    point = dict(row)
    car_row = conn.execute(
        "SELECT car_no FROM kiln_cars WHERE id=?", (point["car_id"],)
    ).fetchone()
    car_no = car_row["car_no"] if car_row else ""
    glaze_seal.assert_grid_writable(conn, car_no, point_sealed=bool(point.get("sealed")))
    new_code = (new_glaze_pt or "").strip()
    if not new_code:
        raise ValueError("新釉号不能为空")
    cur = conn.execute(
        "UPDATE recipe_points SET glaze_pt=? WHERE id=?",
        (new_code, point_id),
    )
    if cur.rowcount != 1:
        raise RuntimeError(f"釉方点#{point_id}改写未命中任何行")
    updated = conn.execute(
        "SELECT * FROM recipe_points WHERE id=?", (point_id,)
    ).fetchone()
    return dict(updated)


def update_point_value_jia(
    conn: sqlite3.Connection,
    *,
    car_no: str,
    point_id: int | None = None,
    point_code: str | None = None,
    new_glaze_pt: str,
    actor: str | None = None,
) -> dict[str, Any]:
    """甲写法：结批后釉方改写与结批标记同一数据库事务。

    已结批 -> :class:`RecipeSealedError`（HTTP 409）并回滚；
    成功则提交并返回改写后的点位。
    """
    point = resolve_point(
        conn, car_no, point_id=point_id, point_code=point_code
    )
    conn.execute("BEGIN IMMEDIATE")
    try:
        updated = apply_point_update(
            conn, point["id"], new_glaze_pt, actor=actor
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return updated


def seal_car_recipe(conn: sqlite3.Connection, car_no: str) -> list[dict[str, Any]]:
    car = kiln_cars.get_car(conn, car_no)
    conn.execute(
        "UPDATE recipe_points SET sealed=1 WHERE car_id=? AND sealed=0",
        (car["id"],),
    )
    conn.commit()
    return list_for_car(conn, car_no)


def describe_points(conn: sqlite3.Connection, car_no: str) -> dict[str, Any]:
    pts = list_for_car(conn, car_no)
    sealed = sum(1 for p in pts if p.get("sealed"))
    seal = glaze_seal.seal_view(conn, car_no)
    return {
        "car_no": car_no,
        "points": pts,
        "total": len(pts),
        "sealed_count": sealed,
        "open_count": len(pts) - sealed,
        "seal": seal,
        "recipe_readonly": bool(seal and seal.get("status") == "sealed"),
        "recipe_editable": not (seal and seal.get("status") == "sealed"),
        "at": _now(),
    }


def cross_line_mismatch(conn: sqlite3.Connection, pail_no: str, expected_line: str) -> dict[str, Any]:
    """釉桶挂线校验（只读诊断，空桩 pail_line 题面补齐写闸）。"""
    cur = conn.execute(
        "SELECT * FROM reclaim_batches WHERE pail_no=?", (pail_no,)
    )
    row = cur.fetchone()
    if not row:
        return {"pail_no": pail_no, "found": False}
    actual = row["line_code"] or ""
    return {
        "pail_no": pail_no,
        "found": True,
        "expected_line": expected_line,
        "actual_line": actual,
        "mismatch": actual != expected_line,
    }