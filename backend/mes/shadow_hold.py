"""错釉影子扣留只读册（题面「整车退回或影子扣留择一」参照）。

tileglaze-04 · 乙写法在此接通：结批后的釉方改笔只进
``shadow_bins(kind='recipe_point_hold')`` 影子扣留匣；正式釉方栏升正前
拒绝覆盖；解批条件（有效封条 / 未升正 / 来源釉号一致 / 解批原因 /
窑操班长席位由 API 层校验）成立时，:func:`promote_recipe_hold`
在同一事务内原子完成撕封条 + 改正式点 + 匣内升正 + 记事件。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.mes import glaze_seal
from backend.mes.mes_errors import YiPromotionError


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


RECIPE_HOLD_KIND = "recipe_point_hold"


def list_bins(conn: sqlite3.Connection, kind: str | None = None) -> list[dict[str, Any]]:
    if kind:
        cur = conn.execute(
            "SELECT * FROM shadow_bins WHERE kind=? ORDER BY id DESC", (kind,)
        )
    else:
        cur = conn.execute("SELECT * FROM shadow_bins ORDER BY id DESC LIMIT 100")
    out = []
    for row in cur.fetchall():
        item = dict(row)
        try:
            item["payload_obj"] = json.loads(row["payload"] or "{}")
        except json.JSONDecodeError:
            item["payload_obj"] = {}
        out.append(item)
    return out


def describe_mis_glaze(conn: sqlite3.Connection, run_no: str) -> dict[str, Any]:
    cur = conn.execute("SELECT id FROM glaze_runs WHERE run_no=?", (run_no,))
    run = cur.fetchone()
    if not run:
        return {"run_no": run_no, "found": False}
    bins = conn.execute(
        "SELECT * FROM shadow_bins WHERE kind='mis_glaze' AND payload LIKE ?",
        (f"%{run_no}%",),
    ).fetchall()
    return {
        "run_no": run_no,
        "found": True,
        "shadow_count": len(bins),
        "items": [dict(b) for b in bins],
        "note": "正式退回或影子扣留写路径在 mis_glaze 空桩择一",
    }


def seed_demo_bin(conn: sqlite3.Connection, run_no: str) -> dict[str, Any]:
    payload = json.dumps({"run_no": run_no, "reason": "demo_shadow", "at": _now()})
    conn.execute(
        "INSERT INTO shadow_bins(kind, payload, promoted) VALUES (?,?,0)",
        ("mis_glaze", payload),
    )
    conn.commit()
    return list_bins(conn, "mis_glaze")[0]


# ---------------------------------------------------------------------------
# tileglaze-04 · 乙写法：釉方改笔影子扣留 + 解批原子升正
# ---------------------------------------------------------------------------

def submit_recipe_hold(
    conn: sqlite3.Connection,
    *,
    car_no: str,
    point_id: int,
    to_glaze_pt: str,
    reason: str,
    actor: str,
    actor_role: str = "operator",
) -> dict[str, Any]:
    """把结批后的釉方改笔收进影子扣留匣。

    只写 ``shadow_bins``，绝不触碰 ``recipe_points`` / ``glaze_runs`` /
    ``reclaim_batches`` / ``spray_booths``——正式釉方栏保持原样。
    """
    from backend.mes import kiln_cars

    car = kiln_cars.get_car(conn, car_no)  # 未登记窑车 -> KeyError
    point = conn.execute(
        "SELECT * FROM recipe_points WHERE id=? AND car_id=?",
        (point_id, car["id"]),
    ).fetchone()
    if point is None:
        raise KeyError(f"釉方点#{point_id}不属于窑车{car_no}或不存在")
    target = (to_glaze_pt or "").strip()
    if not target:
        raise ValueError("扣留改笔必须填写目标釉号")
    payload = {
        "kind": RECIPE_HOLD_KIND,
        "car_no": car_no,
        "point_id": point_id,
        "from_glaze_pt": point["glaze_pt"],
        "to_glaze_pt": target,
        "reason": (reason or "").strip(),
        "actor": actor,
        "actor_role": actor_role,
        "at": _now(),
    }
    conn.execute(
        "INSERT INTO shadow_bins(kind, payload, promoted) VALUES (?,?,0)",
        (RECIPE_HOLD_KIND, json.dumps(payload, ensure_ascii=False)),
    )
    conn.commit()
    return list_recipe_holds(conn)[0]


def list_recipe_holds(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return list_bins(conn, RECIPE_HOLD_KIND)


def promote_recipe_hold(
    conn: sqlite3.Connection,
    bin_id: int,
    *,
    by: str,
    reason: str,
) -> dict[str, Any]:
    """乙口径升正：解批条件成立才在同一事务内原子生效。

    条件：扣留匣存在且为釉方改笔、未升正；窑车有有效封条；
    正式栏当前釉号与扣留来源一致（防旧改笔覆盖新值）；解批原因非空
    （席位权限由 API 层限定为 lead 窑操班长）。

    原子动作：撕封条（car_seals）+ 解除点位封印并写入目标釉号
    （recipe_points）+ 匣标记 promoted=1 + 写 run_events。
    """
    if not reason or not str(reason).strip():
        raise YiPromotionError("解批升正必须填写解批原因（解批条件之一）")

    conn.execute("BEGIN IMMEDIATE")
    try:
        bin_row = conn.execute(
            "SELECT * FROM shadow_bins WHERE id=?", (bin_id,)
        ).fetchone()
        if bin_row is None:
            raise KeyError(f"影子扣留匣#{bin_id}不存在")
        bin_item = dict(bin_row)
        if bin_item.get("kind") != RECIPE_HOLD_KIND:
            raise YiPromotionError(f"扣留匣#{bin_id}不是釉方改笔扣留件")
        if bin_item.get("promoted"):
            raise YiPromotionError(f"扣留改笔#{bin_id}已升正，禁止重复升正")

        payload = json.loads(bin_item.get("payload") or "{}")
        car_no = payload["car_no"]
        point_id = int(payload["point_id"])
        from_code = payload["from_glaze_pt"]
        to_code = payload["to_glaze_pt"]

        if glaze_seal.active_seal(conn, car_no) is None:
            raise YiPromotionError(
                f"窑车{car_no}无有效结批封条（封条已撕或未结批），"
                "釉方栏可按甲通道直接改写，不走影子升正"
            )

        point_row = conn.execute(
            "SELECT * FROM recipe_points WHERE id=?", (point_id,)
        ).fetchone()
        if point_row is None:
            raise KeyError(f"釉方点#{point_id}不存在")
        point = dict(point_row)
        if point["glaze_pt"] != from_code:
            raise YiPromotionError(
                f"釉方栏当前为 {point['glaze_pt']}，与扣留改笔来源 {from_code} "
                "不一致；拒绝用旧扣留件覆盖当前正式值"
            )

        # 1) 解批撕封条（含原因/解批人），同时解除点位封印
        glaze_seal.tear_seal_in_tx(conn, car_no, by=by, reason=reason)
        # 2) 影子改笔原子升正到正式釉方栏
        conn.execute(
            "UPDATE recipe_points SET glaze_pt=?, sealed=0 WHERE id=?",
            (to_code, point_id),
        )
        # 3) 扣留匣升正标记
        conn.execute(
            "UPDATE shadow_bins SET promoted=1 WHERE id=?", (bin_id,)
        )
        # 4) 批次事件留痕（淋釉批次页事件面板可读）
        run_row = conn.execute(
            "SELECT id FROM glaze_runs WHERE car_no=? ORDER BY id LIMIT 1",
            (car_no,),
        ).fetchone()
        if run_row is not None:
            conn.execute(
                """INSERT INTO run_events(run_id, event_type, detail, created_at)
                   VALUES (?,?,?,?)""",
                (
                    run_row["id"],
                    "recipe_hold_promoted",
                    f"影子改笔原子升正：窑车{car_no}釉方点 {from_code} -> {to_code}；"
                    f"解批人 {by}；解批原因 {reason.strip()}",
                    _now(),
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    return {
        "bin": _bin_by_id(conn, bin_id),
        "point": dict(
            conn.execute(
                "SELECT * FROM recipe_points WHERE id=?",
                (payload["point_id"],),
            ).fetchone()
        ),
        "seal": glaze_seal.seal_view(conn, car_no),
    }


def _bin_by_id(conn: sqlite3.Connection, bin_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM shadow_bins WHERE id=?", (bin_id,)).fetchone()
    item = dict(row)
    try:
        item["payload_obj"] = json.loads(row["payload"] or "{}")
    except json.JSONDecodeError:
        item["payload_obj"] = {}
    return item