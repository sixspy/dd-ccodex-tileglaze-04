"""tileglaze-04 · 甲写法红测（pytest 见红为门）。

甲口径（不得与乙口径混用）：
- 结批后的釉方改写与结批标记放在**同一个数据库事务**里核对/落库；
- 窑车 K-08 已结批贴封条（封条 SEAL-K08-TG20261204，批次 TG-2026-1204-01，
  随车釉号 GZ-Amber-12）时，正式釉方点改写必须失败并回滚；
- 正式釉方点零增、零改：GZ-Amber-12 原样保留，点数不增加；
- 该闸口落在窑车调度服务入口（kiln_cars.update_car_recipe_point）与
  釉方点服务（recipe_points.update_point_value_jia），HTTP 层返回 409；
- 封条闸是「封条态」闸，不是全局写死：未结批的 K-11 开放格仍允许操作员改写。

本文件在实现前应整体见红（模块/接口尚不存在）；实现后转绿。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.bootstrap import db as db_mod  # noqa: E402
from backend.mes import glaze_seal, kiln_cars, recipe_points  # noqa: E402
from backend.mes.mes_errors import RecipeSealedError  # noqa: E402
import app as app_mod  # noqa: E402
from app import app  # noqa: E402

CAR = "K-08"
SEAL_NO = "SEAL-K08-TG20261204"
RUN_NO = "TG-2026-1204-01"
AMBER = "GZ-Amber-12"
COBALT = "GZ-Cobalt-09"
JADE = "GZ-Jade-07"
JADE_NEW = "GZ-Jade-08"


@pytest.fixture()
def scene(tmp_path, monkeypatch):
    """隔离临时库 + 标准 K-08 结批现场。"""
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "tgf04_jia.db")
    conn = db_mod.bootstrap()
    recipe_points.add_point(conn, CAR, AMBER, "L1")
    glaze_seal.seal_car_batch(
        conn,
        CAR,
        seal_no=SEAL_NO,
        run_no=RUN_NO,
        glaze_code=AMBER,
        by="kiln01",
        sealed_at="2026-12-04T08:30:00+00:00",
    )
    point_id = recipe_points.list_for_car(conn, CAR)[0]["id"]
    yield {"conn": conn, "point_id": point_id, "db_path": tmp_path / "tgf04_jia.db"}
    conn.close()


@pytest.fixture()
def client(scene, monkeypatch):
    # HTTP 读路径/登录走 app 单例连接，指向本测试的临时库
    monkeypatch.setattr(app_mod, "_conn", scene["conn"])
    return TestClient(app)


def _token(client: TestClient, username: str, password: str) -> str:
    r = client.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


# ---------------------------------------------------------------------------
# 现场自检：封条与点位标记都在
# ---------------------------------------------------------------------------

def test_jia_scene_k08_is_sealed_with_amber12(scene):
    conn = scene["conn"]
    view = glaze_seal.seal_view(conn, CAR)
    assert view is not None
    assert view["status"] == "sealed"
    assert view["seal_no"] == SEAL_NO
    assert view["run_no"] == RUN_NO
    assert view["glaze_code"] == AMBER
    assert view["recipe_readonly"] is True
    assert view["recipe_editable"] is False
    pts = recipe_points.list_for_car(conn, CAR)
    assert len(pts) == 1
    assert pts[0]["glaze_pt"] == AMBER
    assert pts[0]["sealed"] == 1


# ---------------------------------------------------------------------------
# 甲口径核心：窑车调度服务在结批后更新釉方 -> 必须失败
# ---------------------------------------------------------------------------

def test_jia_scheduling_service_refuses_post_seal_rewrite(scene):
    conn = scene["conn"]
    pid = scene["point_id"]

    with pytest.raises(RecipeSealedError) as excinfo:
        # 窑车调度服务入口：结批后的釉方改写
        kiln_cars.update_car_recipe_point(
            conn,
            car_no=CAR,
            point_id=pid,
            new_glaze_pt=COBALT,
            actor="glaze01",
        )

    err = excinfo.value
    assert err.status_code == 409
    assert err.car_no == CAR
    assert err.seal_no == SEAL_NO
    assert "封条" in str(err) or "结批" in str(err)

    # 正式釉方点零改：仍是 GZ-Amber-12 且保持封印
    row = conn.execute(
        "SELECT glaze_pt, sealed FROM recipe_points WHERE id=?", (pid,)
    ).fetchone()
    assert row[0] == AMBER
    assert row[1] == 1
    # 正式釉方点零增
    assert conn.execute("SELECT COUNT(*) FROM recipe_points").fetchone()[0] == 1
    # 封条仍是贴在 K-08 上的有效封条
    seal = conn.execute(
        "SELECT status FROM car_seals WHERE car_no=?", (CAR,)
    ).fetchone()
    assert seal[0] == "sealed"


def test_jia_recipe_service_transaction_rolls_back(scene):
    conn = scene["conn"]
    pid = scene["point_id"]

    with pytest.raises(RecipeSealedError):
        recipe_points.update_point_value_jia(
            conn, car_no=CAR, point_id=pid, new_glaze_pt=COBALT, actor="glaze01"
        )

    # 事务回滚后无任何残留改写
    assert conn.execute(
        "SELECT glaze_pt FROM recipe_points WHERE id=?", (pid,)
    ).fetchone()[0] == AMBER
    # 失败的甲写法不得在争用痕/事件表里制造“成功”假象
    assert conn.execute("SELECT COUNT(*) FROM mutex_marks").fetchone()[0] == 0


def test_jia_post_seal_add_official_point_also_blocked(scene):
    conn = scene["conn"]
    with pytest.raises(RecipeSealedError):
        recipe_points.add_point(conn, CAR, "GZ-Mystery-99", "L1")
    assert conn.execute("SELECT COUNT(*) FROM recipe_points").fetchone()[0] == 1


# ---------------------------------------------------------------------------
# HTTP 层：甲通道 409，页面数据契约保持只读
# ---------------------------------------------------------------------------

def test_jia_http_edit_sealed_k08_returns_409(client, scene):
    token = _token(client, "glaze01", "glaze01")
    r = client.post(
        "/api/mes/recipes/edit",
        headers={"X-Token": token},
        json={
            "car_no": CAR,
            "point_id": scene["point_id"],
            "new_glaze_pt": COBALT,
            "pencil": "铅笔甲",
        },
    )
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["ok"] is False
    assert AMBER in body["error"] or CAR in body["error"] or "封条" in body["error"]

    g = client.get(f"/api/mes/recipes?car={CAR}", headers={"X-Token": token})
    assert g.status_code == 200
    data = g.json()
    assert data["points"][0]["glaze_pt"] == AMBER
    assert data["seal"]["status"] == "sealed"
    assert data["recipe_editable"] is False
    assert data["recipe_readonly"] is True
    assert scene["conn"].execute("SELECT COUNT(*) FROM recipe_points").fetchone()[0] == 1


def test_jia_http_edit_requires_login(client, scene):
    r = client.post(
        "/api/mes/recipes/edit",
        json={"car_no": CAR, "point_id": scene["point_id"], "new_glaze_pt": COBALT},
    )
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# 反“单点救齐”：闸口只认封条态；未结批的 K-11 开放格，操作员改写必须成功
# ---------------------------------------------------------------------------

def test_jia_open_car_k11_operator_can_rewrite(client, scene):
    conn = scene["conn"]
    k11_pid = recipe_points.add_point(conn, "K-11", JADE, "L1")["id"]

    token = _token(client, "glaze01", "glaze01")
    r = client.post(
        "/api/mes/recipes/edit",
        headers={"X-Token": token},
        json={"car_no": "K-11", "point_id": k11_pid, "new_glaze_pt": JADE_NEW,
              "pencil": "淋釉甲班"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["point"]["glaze_pt"] == JADE_NEW

    g = client.get("/api/mes/recipes?car=K-11", headers={"X-Token": token}).json()
    assert g["points"][0]["glaze_pt"] == JADE_NEW
    assert g["seal"] is None
    assert g["recipe_editable"] is True
