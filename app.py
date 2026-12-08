"""瓷砖施釉窑台 · FastAPI（MES 查询串风格）。"""
from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.bootstrap.db import bootstrap, table_counts, connect as db_connect
from backend.bootstrap import operators
from backend.mes import (
    glaze_line,
    glaze_seal,
    kiln_cars,
    kiln_schedule,
    mutex_lane,
    qc_delta,
    reclaim,
    recipe_points,
    shadow_hold,
    spray_booth,
    tile_dispatch,
    formatters,
)
from backend.mes.mes_errors import MesRuleError
from backend.mes.cut_hooks import visc_glaze_stub
from backend.mes.cut_hooks import delta_sign_stub
from backend.mes.cut_hooks import gun_center_stub
from backend.mes.cut_hooks import glaze_seal_stub
from backend.mes.cut_hooks import scale_empty_stub
from backend.mes.cut_hooks import pressure_heat_stub
from backend.mes.cut_hooks import car_race_stub
from backend.mes.cut_hooks import trial_tile_stub
from backend.mes.cut_hooks import dual_tile_stub
from backend.mes.cut_hooks import mis_glaze_stub
from backend.mes.cut_hooks import delta_prefill_stub
from backend.mes.cut_hooks import pail_line_stub
from backend.mes.cut_hooks import booth_race_stub
from backend.mes.cut_hooks import wet_align_stub
from backend.mes.cut_hooks import clean_next_stub

ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT / "frontend"

app = FastAPI(title="瓷砖施釉窑台", version="1.0.0")
_conn: sqlite3.Connection | None = None


class RuleError(Exception):
    pass


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = bootstrap()
        # tileglaze-04：幂等铺陈 K-08 结批封条现场（已存在则不动）
        glaze_seal.ensure_scenario(_conn)
    return _conn


def write_conn() -> sqlite3.Connection:
    """写路径专用连接：每请求一条，配合 busy_timeout 支撑并发车道争用。"""
    c = db_connect()
    c.execute("PRAGMA busy_timeout=8000")
    return c


@app.on_event("startup")
def _startup() -> None:
    conn()


def _user_with_role(
    authorization: str | None = None,
    x_token: str | None = None,
    *,
    roles: set[str] | None = None,
) -> dict:
    user = _user(authorization, x_token)
    if roles and user.get("role") not in roles:
        from backend.mes.mes_errors import RecipeAuthzError

        raise RecipeAuthzError(
            f"席位 {user.get('username')}（{user.get('role')}）无权执行该釉方操作；"
            "窑操班长不得越权改写正式釉方格"
        )
    return user


@app.exception_handler(MesRuleError)
async def _mes_rule(_: Request, exc: MesRuleError):
    return JSONResponse(
        {"ok": False, "error": str(exc), "code": exc.__class__.__name__},
        status_code=exc.status_code,
    )


def _token(authorization: str | None = None, x_token: str | None = None) -> str | None:
    if x_token:
        return x_token
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return None


def _user(authorization: str | None = None, x_token: str | None = None, write: bool = False):
    try:
        return operators.require(_token(authorization, x_token), write=write)
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e


@app.exception_handler(RuleError)
async def _rule(_: Request, exc: RuleError):
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


class LoginBody(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def api_login(body: LoginBody):
    try:
        return operators.login(conn(), body.username, body.password)
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e


@app.exception_handler(PermissionError)
async def _perm(_: Request, exc: PermissionError):
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=401)


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "line": "tileglaze",
        "title": "瓷砖施釉窑台",
        "port": 13811,
        "ui": formatters.export_meta(),
    }


@app.get("/api/mes/runs")
def api_mes_runs(
    status: str | None = Query(default=None),
    q: str | None = Query(default=None),
    car: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    items = glaze_line.list_runs(conn(), status=status, q=q, car=car)
    summary = glaze_line.status_summary(conn())
    return {
        "items": formatters.format_run_list(items),
        "summary": summary,
        "summary_text": formatters.brief_summary(summary),
        "filters": {"status": status, "q": q, "car": car},
    }


@app.get("/api/mes/runs/{run_id}")
def api_mes_run_detail(
    run_id: int,
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    try:
        detail = glaze_line.get_run_detail(conn(), run_id)
        detail["seal"] = glaze_seal.seal_view(conn(), detail["run"]["car_no"])
        return detail
    except KeyError as e:
        raise HTTPException(404, str(e)) from e


@app.get("/api/mes/cars")
def api_mes_cars(
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    c = conn()
    items = formatters.format_car_list(kiln_cars.list_cars(c))
    for item in items:
        view = glaze_seal.seal_view(c, item["car_no"])
        item["seal"] = view
        item["seal_label"] = glaze_seal.seal_label(view)
        item["recipe_readonly"] = bool(view and view.get("status") == "sealed")
        item["recipe_editable"] = not item["recipe_readonly"]
        item["recipe_points"] = recipe_points.list_for_car(c, item["car_no"])
    return {"items": items}


@app.get("/api/mes/reclaim")
def api_mes_reclaim(
    q: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return {"items": formatters.format_reclaim_list(reclaim.list_reclaim(conn(), q=q))}


@app.get("/api/mes/booths")
def api_mes_booths(
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return {"items": spray_booth.list_booths(conn())}


@app.get("/api/mes/schedule")
def api_mes_schedule(
    car: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    zones = kiln_schedule.all_profiles()
    timeline = kiln_schedule.timeline_for_car(car or "K-00", 5) if car else []
    return {"zones": zones, "timeline": timeline, "cuts": kiln_schedule.CUTS}


@app.get("/api/mes/mutex")
def api_mes_mutex(
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    c = conn()
    return {"items": mutex_lane.recent(c), "claims": mutex_lane.list_claims(c)}


@app.get("/api/mes/recipes")
def api_mes_recipes(
    car: str = Query(...),
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    try:
        return recipe_points.describe_points(conn(), car)
    except KeyError as e:
        raise HTTPException(404, str(e)) from e


class RecipeEditBody(BaseModel):
    car_no: str
    point_id: int | None = None
    cell: str | None = None  # 车道格标签（通常为当前釉号）；脚本并发时显式传同一格
    new_glaze_pt: str
    pencil: str | None = None
    round_id: str | None = None


@app.post("/api/mes/recipes/edit")
def api_mes_recipe_edit(
    body: RecipeEditBody,
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    """甲通道（并经互斥车道裁决）：正式釉方点改写。

    席位限 operator（淋釉操作）；lead 窑操班长直接改格 -> 403 越权。
    已结批 K-08 在事务封条闸处 -> 409，正式点零增零改。
    同 round_id 同格并发时，败方返回 409 + outcome=loser 且 mutex_marks 留痕。
    """
    user = _user_with_role(authorization, x_token, roles={"operator"})
    new_code = (body.new_glaze_pt or "").strip()
    if not new_code:
        raise MesRuleError("新釉号不能为空")
    if body.point_id is None and not body.cell:
        raise MesRuleError("必须指定 point_id 或 cell")

    c = write_conn()
    try:
        point = recipe_points.resolve_point(
            c,
            body.car_no,
            point_id=body.point_id,
            point_code=body.cell if body.point_id is None else None,
        )
        cell_label = (body.cell or point["glaze_pt"]).strip()
        lock_name = mutex_lane.point_lock_name(body.car_no, cell_label)
        round_id = body.round_id or uuid.uuid4().hex
        contender = (body.pencil or user.get("username") or "operator").strip()

        result = mutex_lane.contend_point_edit(
            c,
            lock_name=lock_name,
            round_id=round_id,
            contender=contender,
            apply=lambda tx: recipe_points.apply_point_update(
                tx, point["id"], new_code, actor=user["username"]
            ),
        )
        if result["outcome"] == "loser":
            return JSONResponse({"ok": False, **result}, status_code=409)
        return {"ok": True, "lane": result, "point": result.get("applied")}
    except KeyError as e:
        raise HTTPException(404, str(e)) from e
    finally:
        c.close()


class CarSealBody(BaseModel):
    seal_no: str | None = None
    run_no: str | None = None
    glaze_code: str | None = None


@app.post("/api/mes/cars/{car_no}/seal")
def api_mes_car_seal(
    car_no: str,
    body: CarSealBody,
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    """结批贴封条（窑车调度动作；operator/lead 可执行）。"""
    user = _user_with_role(authorization, x_token, roles={"operator", "lead"})
    c = write_conn()
    try:
        view = glaze_seal.seal_car_batch(
            c,
            car_no,
            seal_no=body.seal_no,
            run_no=body.run_no,
            glaze_code=body.glaze_code,
            by=user["username"],
        )
        if body.run_no:
            run = c.execute(
                "SELECT id FROM glaze_runs WHERE run_no=?", (body.run_no,)
            ).fetchone()
            if run is not None:
                glaze_line.log_event(
                    c,
                    run["id"],
                    "car_seal",
                    f"窑车{car_no}结批贴封条 {view['seal_no']}，"
                    f"随车釉号 {view.get('glaze_code') or '—'}",
                )
        return {"ok": True, "seal": view}
    except KeyError as e:
        raise HTTPException(404, str(e)) from e
    finally:
        c.close()


class RecipeHoldBody(BaseModel):
    car_no: str
    point_id: int
    to_glaze_pt: str
    reason: str = ""


@app.post("/api/mes/recipes/hold")
def api_mes_recipe_hold(
    body: RecipeHoldBody,
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    """乙通道入口：结批后的改笔只收进影子扣留匣（operator/lead 可投）。"""
    user = _user_with_role(authorization, x_token, roles={"operator", "lead"})
    c = write_conn()
    try:
        item = shadow_hold.submit_recipe_hold(
            c,
            car_no=body.car_no,
            point_id=body.point_id,
            to_glaze_pt=body.to_glaze_pt,
            reason=body.reason,
            actor=user["username"],
            actor_role=user["role"],
        )
        return {"ok": True, "item": item}
    except KeyError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise MesRuleError(str(e)) from e
    finally:
        c.close()


@app.get("/api/mes/recipes/holds")
def api_mes_recipe_holds(
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return {"items": shadow_hold.list_recipe_holds(conn())}


class RecipePromoteBody(BaseModel):
    reason: str = ""


@app.post("/api/mes/recipes/holds/{bin_id}/promote")
def api_mes_recipe_promote(
    bin_id: int,
    body: RecipePromoteBody,
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    """乙通道升正：解批条件成立才原子升正（仅 lead 窑操班长）。"""
    user = _user_with_role(authorization, x_token, roles={"lead"})
    c = write_conn()
    try:
        result = shadow_hold.promote_recipe_hold(
            c, bin_id, by=user["username"], reason=body.reason
        )
        return {"ok": True, **result}
    except KeyError as e:
        raise HTTPException(404, str(e)) from e
    finally:
        c.close()


@app.get("/api/mes/dispatch")
def api_mes_dispatch(
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return {
        "rules": tile_dispatch.scan_all(False, "draft"),
        "trial_gate": tile_dispatch.retail_tag_gate(True, True),
        "table_counts": table_counts(conn()),
    }


@app.get("/api/mes/shadow")
def api_mes_shadow(
    authorization: str | None = Header(default=None),
    x_token: str | None = Header(default=None),
):
    _user(authorization, x_token)
    return {"items": shadow_hold.list_bins(conn())}


@app.get("/api/mes/stubs")
def api_mes_stubs():
    return {
        "items": [
            {'module': 'visc_glaze_stub', **visc_glaze_stub.status()},
            {'module': 'delta_sign_stub', **delta_sign_stub.status()},
            {'module': 'gun_center_stub', **gun_center_stub.status()},
            {'module': 'glaze_seal_stub', **glaze_seal_stub.status()},
            {'module': 'scale_empty_stub', **scale_empty_stub.status()},
            {'module': 'pressure_heat_stub', **pressure_heat_stub.status()},
            {'module': 'car_race_stub', **car_race_stub.status()},
            {'module': 'trial_tile_stub', **trial_tile_stub.status()},
            {'module': 'dual_tile_stub', **dual_tile_stub.status()},
            {'module': 'mis_glaze_stub', **mis_glaze_stub.status()},
            {'module': 'delta_prefill_stub', **delta_prefill_stub.status()},
            {'module': 'pail_line_stub', **pail_line_stub.status()},
            {'module': 'booth_race_stub', **booth_race_stub.status()},
            {'module': 'wet_align_stub', **wet_align_stub.status()},
            {'module': 'clean_next_stub', **clean_next_stub.status()}
        ]
    }

@app.get("/api/mes/cut_hooks/visc_glaze_stub")
def hook_visc_glaze_stub():
    return visc_glaze_stub.status()


@app.get("/api/mes/cut_hooks/delta_sign_stub")
def hook_delta_sign_stub():
    return delta_sign_stub.status()


@app.get("/api/mes/cut_hooks/gun_center_stub")
def hook_gun_center_stub():
    return gun_center_stub.status()


@app.get("/api/mes/cut_hooks/glaze_seal_stub")
def hook_glaze_seal_stub():
    return glaze_seal_stub.status()


@app.get("/api/mes/cut_hooks/scale_empty_stub")
def hook_scale_empty_stub():
    return scale_empty_stub.status()


@app.get("/api/mes/cut_hooks/pressure_heat_stub")
def hook_pressure_heat_stub():
    return pressure_heat_stub.status()


@app.get("/api/mes/cut_hooks/car_race_stub")
def hook_car_race_stub():
    return car_race_stub.status()


@app.get("/api/mes/cut_hooks/trial_tile_stub")
def hook_trial_tile_stub():
    return trial_tile_stub.status()


@app.get("/api/mes/cut_hooks/dual_tile_stub")
def hook_dual_tile_stub():
    return dual_tile_stub.status()


@app.get("/api/mes/cut_hooks/mis_glaze_stub")
def hook_mis_glaze_stub():
    return mis_glaze_stub.status()


@app.get("/api/mes/cut_hooks/delta_prefill_stub")
def hook_delta_prefill_stub():
    return delta_prefill_stub.status()


@app.get("/api/mes/cut_hooks/pail_line_stub")
def hook_pail_line_stub():
    return pail_line_stub.status()


@app.get("/api/mes/cut_hooks/booth_race_stub")
def hook_booth_race_stub():
    return booth_race_stub.status()


@app.get("/api/mes/cut_hooks/wet_align_stub")
def hook_wet_align_stub():
    return wet_align_stub.status()


@app.get("/api/mes/cut_hooks/clean_next_stub")
def hook_clean_next_stub():
    return clean_next_stub.status()


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/assets", StaticFiles(directory=str(FRONTEND / "assets")), name="assets")
