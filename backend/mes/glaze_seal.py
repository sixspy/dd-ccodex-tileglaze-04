"""tileglaze-04 · 窑车结批封条领域服务。

主链路：**窑车结批后禁改釉方点**。

- ``car_seals`` 是窑车级封条权威态（一张封条对应一辆窑车一次结批）；
  ``recipe_points.sealed`` 是点位冗余标记，二者在结批事务里一起落。
- 甲写法（:mod:`backend.mes.recipe_points` 的 ``update_point_value_jia``）
  在 ``BEGIN IMMEDIATE`` 同一事务内核对本封条并改写，已结批即
  :class:`~backend.mes.mes_errors.RecipeSealedError`，正式釉方点零增零改。
- 乙写法（:mod:`backend.mes.shadow_hold`）把结批后的改笔收入影子扣留匣，
  解批条件成立时在同一事务内撕封条 + 升正。

本模块只做封条状态与视图，不直接写釉方内容（避免与甲/乙口径混用）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.mes import kiln_cars
from backend.mes.mes_errors import YiPromotionError


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def active_seal(conn: sqlite3.Connection, car_no: str) -> dict[str, Any] | None:
    """返回窑车当前有效（未撕）封条；无则 None。"""
    cur = conn.execute(
        "SELECT * FROM car_seals WHERE car_no=? AND status='sealed' ORDER BY id DESC LIMIT 1",
        (car_no,),
    )
    row = cur.fetchone()
    return dict(row) if row else None


def seal_label(view: dict[str, Any] | None) -> str:
    """页上封条文案（窑车页“从窑车看封条”）。"""
    if not view:
        return "无结批封条 · 釉方格可按权限维护"
    if view.get("status") == "sealed":
        bits = [f"封条 {view.get('seal_no')} 已贴"]
        if view.get("run_no"):
            bits.append(f"结批 {view['run_no']}")
        if view.get("glaze_code"):
            bits.append(f"随车釉号 {view['glaze_code']}")
        bits.append("封条未撕 · 釉方格只许读")
        return "｜".join(bits)
    return (
        f"封条 {view.get('seal_no')} 已撕（解批人 {view.get('torn_by') or '—'}，"
        f"{(view.get('torn_at') or '')[:19]}）"
    )


def seal_view(conn: sqlite3.Connection, car_no: str) -> dict[str, Any] | None:
    """封条 + 页面只读契约字段。"""
    cur = conn.execute(
        "SELECT * FROM car_seals WHERE car_no=? ORDER BY id DESC LIMIT 1",
        (car_no,),
    )
    row = cur.fetchone()
    if not row:
        return None
    view = dict(row)
    view["sealed"] = view.get("status") == "sealed"
    view["recipe_readonly"] = view["sealed"]
    view["recipe_editable"] = not view["sealed"]
    view["seal_label"] = seal_label(view)
    return view


def assert_grid_writable(
    conn: sqlite3.Connection,
    car_no: str,
    *,
    point_sealed: bool = False,
) -> None:
    """甲口径封条闸：封条有效或点位带封印时，正式釉方格只读。

    必须在调用方的写事务内调用（配合 ``BEGIN IMMEDIATE``），
    使“核对封条”与“改写釉方点”原子化。
    """
    seal = active_seal(conn, car_no)
    if seal is not None:
        from backend.mes.mes_errors import RecipeSealedError

        raise RecipeSealedError(
            f"窑车{car_no}已结批贴封条（{seal['seal_no']}，"
            f"随车釉号 {seal.get('glaze_code') or '—'}）；封条未撕，釉方格只许读。"
            f"结批后改笔请入影子扣留匣，解批条件成立后原子升正。",
            car_no=car_no,
            seal_no=seal["seal_no"],
        )
    if point_sealed:
        from backend.mes.mes_errors import RecipeSealedError

        raise RecipeSealedError(
            f"窑车{car_no}釉方点已随结批封印，禁止改写；封条未撕，釉方格只许读。",
            car_no=car_no,
        )


def seal_car_batch(
    conn: sqlite3.Connection,
    car_no: str,
    *,
    seal_no: str | None = None,
    run_no: str | None = None,
    glaze_code: str | None = None,
    by: str = "system",
    sealed_at: str | None = None,
) -> dict[str, Any]:
    """结批贴封条（结批标记与点位封印同一事务）。幂等：已有有效封条则原样返回。"""
    car = kiln_cars.get_car(conn, car_no)  # 未登记窑车抛 KeyError
    existing = active_seal(conn, car_no)
    if existing is not None:
        return seal_view(conn, car_no)  # type: ignore[return-value]

    now = sealed_at or _now()
    seal_no = seal_no or f"SEAL-{car_no}-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """INSERT INTO car_seals(car_no, seal_no, run_no, glaze_code, sealed_by, sealed_at, status)
               VALUES (?,?,?,?,?,?,'sealed')""",
            (car_no, seal_no, run_no, glaze_code, by, now),
        )
        conn.execute(
            "UPDATE recipe_points SET sealed=1 WHERE car_id=? AND sealed=0",
            (car["id"],),
        )
        conn.execute(
            "UPDATE kiln_cars SET load_status='sealed', updated_at=? WHERE car_no=?",
            (_now(), car_no),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return seal_view(conn, car_no)  # type: ignore[return-value]


def tear_seal_in_tx(
    conn: sqlite3.Connection,
    car_no: str,
    *,
    by: str,
    reason: str,
    at: str | None = None,
) -> dict[str, Any]:
    """乙升正事务内调用：撕封条并解除点位封印（不自行提交）。

    解批条件不成立（无有效封条/原因空）抛 :class:`YiPromotionError`。
    """
    if not reason or not str(reason).strip():
        raise YiPromotionError("解批升正必须填写解批原因（解批条件之一）")
    now = at or _now()
    cur = conn.execute(
        """UPDATE car_seals
           SET status='torn', torn_by=?, torn_at=?, unseal_reason=?
           WHERE car_no=? AND status='sealed'""",
        (by, now, reason.strip(), car_no),
    )
    if cur.rowcount == 0:
        raise YiPromotionError(f"窑车{car_no}没有有效结批封条，不满足解批条件")
    car = kiln_cars.get_car(conn, car_no)
    conn.execute("UPDATE recipe_points SET sealed=0 WHERE car_id=?", (car["id"],))
    conn.execute(
        "UPDATE kiln_cars SET load_status='loaded', updated_at=? WHERE car_no=?",
        (now, car_no),
    )
    return seal_view(conn, car_no)  # type: ignore[return-value]


def ensure_scenario(conn: sqlite3.Connection) -> dict[str, Any]:
    """幂等铺陈 tileglaze-04 标准现场（应用启动/首请求时调用）。

    - K-08 / TG-2026-1204-01 / GZ-Amber-12：已结批、封条 SEAL-K08-TG20261204 已贴；
    - K-11 / TG-2026-1204-02 / GZ-Jade-07：开放格，供车道并发脚本与甲闸反例使用。
    """
    out: dict[str, Any] = {"k08_seal": None, "k11_point": None}

    car8 = kiln_cars.get_car(conn, "K-08")
    row = conn.execute(
        "SELECT id FROM recipe_points WHERE car_id=? AND glaze_pt='GZ-Amber-12'",
        (car8["id"],),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO recipe_points(car_id, glaze_pt, line_code, sealed) VALUES (?,?,?,1)",
            (car8["id"], "GZ-Amber-12", "L1"),
        )
        conn.commit()
    if active_seal(conn, "K-08") is None:
        seal_car_batch(
            conn,
            "K-08",
            seal_no="SEAL-K08-TG20261204",
            run_no="TG-2026-1204-01",
            glaze_code="GZ-Amber-12",
            by="kiln01",
            sealed_at="2026-12-04T08:30:00+00:00",
        )
    out["k08_seal"] = seal_view(conn, "K-08")

    car11 = kiln_cars.get_car(conn, "K-11")
    row = conn.execute(
        "SELECT id FROM recipe_points WHERE car_id=? AND glaze_pt='GZ-Jade-07'",
        (car11["id"],),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO recipe_points(car_id, glaze_pt, line_code, sealed) VALUES (?,?,?,0)",
            (car11["id"], "GZ-Jade-07", "L1"),
        )
        conn.commit()
    out["k11_point"] = dict(
        conn.execute(
            "SELECT * FROM recipe_points WHERE car_id=? AND glaze_pt='GZ-Jade-07'",
            (car11["id"],),
        ).fetchone()
    )
    return out
