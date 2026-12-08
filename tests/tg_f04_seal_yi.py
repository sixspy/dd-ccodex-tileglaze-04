"""tileglaze-04 · 乙写法红测（pytest 见红为门）。

乙口径（不得与甲口径混用）：
- 结批后的改笔**只收进影子扣留匣**（shadow_bins / kind=recipe_point_hold），
  正式釉方栏在升正前拒绝任何覆盖，GZ-Amber-12 不动；
- 只有解批条件成立（有效封条 + 未升正 + 来源釉号一致 + 解批原因 +
  窑操班长 lead 席位）才在**同一事务**内原子「撕封条 + 改正式点 +
  匣内升正 + 记事件」；
- 窑车页/接口不得把已结批的 K-08 画成仍可改方的假绿：
  /api/mes/cars 与 /api/mes/recipes 必须给出 seal 态与 recipe_editable=False；
- 登录页席位边界：窑操班长 kiln01（lead）不得直接改正式格（403 越权），
  但可以把疑似改笔投入影子扣留匣、并在解批条件成立时升正；
  只读质检 view01 连扣留都不能提交；
- 五个页面的下游口径：淋釉批次 TG-2026-1204-01 的釉号始终是 GZ-Amber-12
  （不跟釉方格改）；喷釉位 SP-02 不承接改方；回收釉 RC-TG-01 桶号
  PAIL-L1-09 不改。

本文件在实现前应整体见红；实现后转绿。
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
from backend.mes import glaze_seal, recipe_points, shadow_hold  # noqa: E402
from backend.mes.mes_errors import YiPromotionError  # noqa: E402
import app as app_mod  # noqa: E402
from app import app  # noqa: E402

CAR = "K-08"
SEAL_NO = "SEAL-K08-TG20261204"
RUN_NO = "TG-2026-1204-01"
AMBER = "GZ-Amber-12"
COBALT = "GZ-Cobalt-09"
PAIL = "PAIL-L1-09"
BOOTH = "SP-02"


@pytest.fixture()
def scene(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "tgf04_yi.db")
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
    yield {"conn": conn, "point_id": point_id, "db_path": tmp_path / "tgf04_yi.db"}
    conn.close()


@pytest.fixture()
def client(scene, monkeypatch):
    monkeypatch.setattr(app_mod, "_conn", scene["conn"])
    return TestClient(app)


def _token(client: TestClient, username: str, password: str) -> str:
    r = client.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _hold(client: TestClient, token: str, point_id: int, code: str = COBALT,
          reason: str = "巡检发现铅笔字被擦掉重写，疑似错色"):
    return client.post(
        "/api/mes/recipes/hold",
        headers={"X-Token": token},
        json={"car_no": CAR, "point_id": point_id, "to_glaze_pt": code, "reason": reason},
    )


# ---------------------------------------------------------------------------
# 假绿核查（窑车层）：已结批必须显式呈现封条 + 只读
# ---------------------------------------------------------------------------

def test_yi_cars_api_marks_sealed_k08_not_fake_green(client):
    token = _token(client, "glaze01", "glaze01")
    r = client.get("/api/mes/cars", headers={"X-Token": token})
    assert r.status_code == 200, r.text
    cars = {c["car_no"]: c for c in r.json()["items"]}

    k08 = cars[CAR]
    assert k08["seal"] is not None
    assert k08["seal"]["status"] == "sealed"
    assert k08["seal"]["seal_no"] == SEAL_NO
    assert k08["seal"]["glaze_code"] == AMBER
    assert k08["recipe_readonly"] is True
    assert k08["recipe_editable"] is False
    assert "封条" in k08["seal_label"]
    # 釉方格数据随窑车页下发，供页面画只读格
    codes = [p["glaze_pt"] for p in k08["recipe_points"]]
    assert codes == [AMBER]

    # 未结批的 K-11 不得被连带画成只读（假绿/假红都不行）
    k11 = cars["K-11"]
    assert k11["seal"] is None
    assert k11["recipe_editable"] is True
    assert k11["recipe_readonly"] is False


def test_yi_recipes_api_readonly_contract(client):
    token = _token(client, "glaze01", "glaze01")
    r = client.get(f"/api/mes/recipes?car={CAR}", headers={"X-Token": token})
    data = r.json()
    assert data["seal"]["status"] == "sealed"
    assert data["recipe_editable"] is False
    assert data["recipe_readonly"] is True
    assert data["open_count"] == 0
    assert data["sealed_count"] == 1


# ---------------------------------------------------------------------------
# 乙口径核心 1：结批后的改笔只进影子扣留匣，正式栏不动
# ---------------------------------------------------------------------------

def test_yi_post_seal_change_goes_only_to_shadow_bin(client, scene):
    kiln_token = _token(client, "kiln01", "kiln01")  # 窑操班长登录

    r = _hold(client, kiln_token, scene["point_id"])
    assert r.status_code == 200, r.text
    bin_item = r.json()["item"]
    assert bin_item["kind"] == "recipe_point_hold"
    assert bin_item["promoted"] == 0
    payload = bin_item["payload_obj"]
    assert payload["car_no"] == CAR
    assert payload["point_id"] == scene["point_id"]
    assert payload["from_glaze_pt"] == AMBER
    assert payload["to_glaze_pt"] == COBALT
    assert payload["actor"] == "kiln01"
    assert payload["actor_role"] == "lead"

    # 正式釉方栏纹丝不动
    g = client.get(f"/api/mes/recipes?car={CAR}", headers={"X-Token": kiln_token}).json()
    assert g["points"][0]["glaze_pt"] == AMBER
    assert g["points"][0]["sealed"] == 1

    # 扣留匣册里能查到这笔
    h = client.get("/api/mes/recipes/holds", headers={"X-Token": kiln_token})
    assert h.status_code == 200
    holds = h.json()["items"]
    assert len(holds) == 1
    assert holds[0]["id"] == bin_item["id"]

    # 影子服务直连口径一致
    bins = shadow_hold.list_recipe_holds(scene["conn"])
    assert len(bins) == 1 and bins[0]["promoted"] == 0


def test_yi_direct_overwrite_before_promote_is_refused(client, scene):
    op_token = _token(client, "glaze01", "glaze01")
    hr = _hold(client, op_token, scene["point_id"])
    assert hr.status_code == 200

    # 升正前任何直接覆盖正式栏的尝试都被封条闸拒绝（甲闸仍是乙的前置边界）
    r = client.post(
        "/api/mes/recipes/edit",
        headers={"X-Token": op_token},
        json={"car_no": CAR, "point_id": scene["point_id"], "new_glaze_pt": COBALT},
    )
    assert r.status_code == 409
    assert client.get(f"/api/mes/recipes?car={CAR}", headers={"X-Token": op_token}).json()[
        "points"
    ][0]["glaze_pt"] == AMBER


# ---------------------------------------------------------------------------
# 登录页席位边界：窑操班长越权改格必须被拦
# ---------------------------------------------------------------------------

def test_yi_kiln_lead_cannot_directly_edit_grid_but_can_hold(client, scene):
    lead = _token(client, "kiln01", "kiln01")

    # 班长直接改正式釉方格 -> 403 越权（角色闸先于封条闸）
    r = client.post(
        "/api/mes/recipes/edit",
        headers={"X-Token": lead},
        json={"car_no": CAR, "point_id": scene["point_id"], "new_glaze_pt": COBALT,
              "pencil": "窑操班长"},
    )
    assert r.status_code == 403, r.text
    assert "越权" in r.json()["error"] or "无权" in r.json()["error"]
    assert recipe_points.list_for_car(scene["conn"], CAR)[0]["glaze_pt"] == AMBER

    # 班长把疑似改笔投入影子扣留匣 -> 允许（这不是改格）
    hr = _hold(client, lead, scene["point_id"], reason="班长巡检扣留")
    assert hr.status_code == 200, hr.text


def test_yi_viewer_cannot_submit_hold(client, scene):
    viewer = _token(client, "view01", "view01")
    r = _hold(client, viewer, scene["point_id"])
    assert r.status_code == 403
    assert len(shadow_hold.list_recipe_holds(scene["conn"])) == 0


def test_yi_anonymous_cannot_hold(client, scene):
    r = _hold(client, "", scene["point_id"])
    assert r.status_code == 401


# ---------------------------------------------------------------------------
# 乙口径核心 2：解批条件不成立不得升正；成立才原子升正
# ---------------------------------------------------------------------------

def test_yi_promote_requires_lead_role(client, scene):
    op = _token(client, "glaze01", "glaze01")
    bin_id = _hold(client, op, scene["point_id"]).json()["item"]["id"]

    # 淋釉操作员无权解批升正（解批权在窑操班长）
    r = client.post(
        f"/api/mes/recipes/holds/{bin_id}/promote",
        headers={"X-Token": op},
        json={"reason": "我要升正"},
    )
    assert r.status_code == 403
    assert shadow_hold.list_recipe_holds(scene["conn"])[0]["promoted"] == 0


def test_yi_promote_blocked_without_unseal_reason(client, scene):
    lead = _token(client, "kiln01", "kiln01")
    bin_id = _hold(client, lead, scene["point_id"]).json()["item"]["id"]

    r = client.post(
        f"/api/mes/recipes/holds/{bin_id}/promote",
        headers={"X-Token": lead},
        json={"reason": "   "},
    )
    assert r.status_code == 409
    assert r.json()["ok"] is False

    conn = scene["conn"]
    assert conn.execute("SELECT promoted FROM shadow_bins WHERE id=?", (bin_id,)).fetchone()[0] == 0
    assert conn.execute("SELECT glaze_pt FROM recipe_points WHERE id=?",
                        (scene["point_id"],)).fetchone()[0] == AMBER
    assert conn.execute("SELECT status FROM car_seals WHERE car_no=?", (CAR,)).fetchone()[0] == "sealed"


def test_yi_promote_is_atomic_when_unseal_conditions_hold(client, scene):
    conn = scene["conn"]
    lead = _token(client, "kiln01", "kiln01")
    bin_id = _hold(client, lead, scene["point_id"],
                  reason="色差质检复核 GZ-Cobalt-09 与样一致，批准解批").json()["item"]["id"]

    r = client.post(
        f"/api/mes/recipes/holds/{bin_id}/promote",
        headers={"X-Token": lead},
        json={"reason": "色差复核通过，窑车 K-08 解批，影子改笔原子升正"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["point"]["glaze_pt"] == COBALT
    assert body["seal"]["status"] == "torn"
    assert body["seal"]["torn_by"] == "kiln01"
    assert body["bin"]["promoted"] == 1

    # 库内四件事同一事务落齐
    pt_row = conn.execute(
        "SELECT glaze_pt, sealed FROM recipe_points WHERE id=?",
        (scene["point_id"],),
    ).fetchone()
    assert (pt_row[0], pt_row[1]) == (COBALT, 0)
    seal_row = conn.execute(
        "SELECT status, torn_by, unseal_reason FROM car_seals WHERE car_no=?", (CAR,)
    ).fetchone()
    assert seal_row[0] == "torn" and seal_row[1] == "kiln01" and seal_row[2]
    assert conn.execute("SELECT promoted FROM shadow_bins WHERE id=?", (bin_id,)).fetchone()[0] == 1
    ev = conn.execute(
        "SELECT event_type, detail FROM run_events WHERE run_id=1 ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert ev[0] == "recipe_hold_promoted"
    assert COBALT in ev[1] and AMBER in ev[1]

    # 重复升正被拒（幂等闸门）
    r2 = client.post(
        f"/api/mes/recipes/holds/{bin_id}/promote",
        headers={"X-Token": lead},
        json={"reason": "再次升正"},
    )
    assert r2.status_code == 409


def test_yi_service_promote_requires_matching_source_code(scene):
    """来源釉号与正式栏当前值不一致时拒绝覆盖（防升正旧改笔）。"""
    conn = scene["conn"]
    bin_item = shadow_hold.submit_recipe_hold(
        conn, car_no=CAR, point_id=scene["point_id"], to_glaze_pt=COBALT,
        reason="test", actor="kiln01", actor_role="lead",
    )
    # 有人绕过扣留把正式栏改成别的值
    conn.execute("UPDATE recipe_points SET glaze_pt='GZ-Other-00' WHERE id=?",
                 (scene["point_id"],))
    conn.commit()
    with pytest.raises(YiPromotionError):
        shadow_hold.promote_recipe_hold(
            conn, bin_item["id"], by="kiln01", reason="解批升正"
        )
    # 失败回滚：封条仍在、匣未升正、正式栏保持 GZ-Other-00（不被旧改笔覆盖）
    assert conn.execute("SELECT status FROM car_seals WHERE car_no=?", (CAR,)).fetchone()[0] == "sealed"
    assert conn.execute("SELECT promoted FROM shadow_bins WHERE id=?",
                        (bin_item["id"],)).fetchone()[0] == 0


# ---------------------------------------------------------------------------
# 五页下游口径：淋釉批次釉号不跟变；喷釉位不承接；回收釉不改桶
# ---------------------------------------------------------------------------

def test_yi_downstream_pages_keep_batch_glaze_booth_and_pail(client, scene):
    token = _token(client, "glaze01", "glaze01")
    bin_id = _hold(client, token, scene["point_id"]).json()["item"]["id"]

    # 淋釉批次页：TG-2026-1204-01 / K-08 的釉号仍是 GZ-Amber-12
    runs = client.get("/api/mes/runs?car=K-08", headers={"X-Token": token}).json()["items"]
    tg01 = next(r for r in runs if r["run_no"] == RUN_NO)
    assert tg01["glaze_code"] == AMBER

    detail = client.get("/api/mes/runs/1", headers={"X-Token": token}).json()
    assert detail["run"]["glaze_code"] == AMBER
    assert detail["seal"] is not None
    assert detail["seal"]["glaze_code"] == AMBER  # 封条随车釉号快照

    # 即使乙流程走完升正，历史批次釉号也不被釉方格改写带着走
    lead = _token(client, "kiln01", "kiln01")
    pr = client.post(f"/api/mes/recipes/holds/{bin_id}/promote",
                     headers={"X-Token": lead}, json={"reason": "解批升正"})
    assert pr.status_code == 200
    detail2 = client.get("/api/mes/runs/1", headers={"X-Token": token}).json()
    assert detail2["run"]["glaze_code"] == AMBER

    # 喷釉位页：SP-02 仍只记录对中/占用，没有承接任何改方
    booths = client.get("/api/mes/booths", headers={"X-Token": token}).json()["items"]
    sp02 = next(b for b in booths if b["booth_code"] == BOOTH)
    assert sp02["gun_centered"] == 1
    assert (sp02.get("holder") or "") == ""
    assert "glaze_pt" not in sp02 and "new_glaze_pt" not in sp02

    # 回收釉页：RC-TG-01 桶号 PAIL-L1-09 不改
    reclaim = client.get("/api/mes/reclaim", headers={"X-Token": token}).json()["items"]
    rc01 = next(b for b in reclaim if b["batch_no"] == "RC-TG-01")
    assert rc01["pail_no"] == PAIL
    assert rc01["line_code"] == "L1"
