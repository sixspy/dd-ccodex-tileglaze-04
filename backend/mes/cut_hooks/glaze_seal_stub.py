"""切口 #04 · 窑车结批后禁改釉方点（tileglaze / glaze_seal_stub）。

tileglaze-04 已在主服务分层接通：
- 甲写法（同事务硬拒）：``backend.mes.glaze_seal`` +
  ``backend.mes.recipe_points.update_point_value_jia`` +
  ``backend.mes.kiln_cars.update_car_recipe_point``；
- 乙写法（影子扣留 + 解批原子升正）：``backend.mes.shadow_hold``；
- 争用败方留痕：``backend.mes.mutex_lane.contend_point_edit``。

本模块保留切口登记与 ``attempt`` 委托，供 ``/api/mes/stubs`` 与
``/api/mes/cut_hooks/glaze_seal_stub`` 展示接通状态。
"""
from __future__ import annotations

import sqlite3
from typing import Any

CUT = "窑车结批后禁改釉方点"


def status() -> dict[str, Any]:
    return {
        "stub": True,
        "cut": CUT,
        "implemented": True,
        "module": "glaze_seal_stub",
        "wired": [
            "backend.mes.glaze_seal.car_seals/封条闸",
            "backend.mes.recipe_points.update_point_value_jia(甲·同事务)",
            "backend.mes.shadow_hold.submit_recipe_hold/promote_recipe_hold(乙·扣留升正)",
            "backend.mes.mutex_lane.contend_point_edit(争用败方留痕)",
            "POST /api/mes/recipes/edit | /hold | /holds/{id}/promote",
        ],
    }


def attempt(payload: dict[str, Any] | None = None, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """委托甲写法执行一次结批后改写核对。

    不传 conn 时维持空桩语义（未接通的旧调用方会得到明确提示）。
    """
    payload = payload or {}
    if conn is None:
        raise NotImplementedError(
            f"空桩未接通：{CUT}；正式写路径见 "
            "recipe_points.update_point_value_jia / POST /api/mes/recipes/edit"
        )
    from backend.mes import recipe_points

    return recipe_points.update_point_value_jia(
        conn,
        car_no=payload["car_no"],
        point_id=payload.get("point_id"),
        point_code=payload.get("cell") or payload.get("glaze_pt"),
        new_glaze_pt=payload["new_glaze_pt"],
        actor=payload.get("actor"),
    )


def describe() -> str:
    return (
        "现状：切口 #04 已分层接通——甲通道在同一事务内核对 K-08 结批封条并拒绝改写，"
        "正式釉方点零增零改；乙通道把改笔收入影子扣留匣，解批条件成立才原子升正；"
        "同格并发由互斥车道裁决并留下败方。封条未撕，釉方格只许读。"
    )
