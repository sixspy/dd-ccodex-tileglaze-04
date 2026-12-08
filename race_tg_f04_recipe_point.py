#!/usr/bin/env python3
"""tileglaze-04 · 并发双请求脚本：同时改两个釉方点。

用法（先起服务）：
    /workspace/.venv/bin/uvicorn app:app --host 127.0.0.1 --port 13811
    /workspace/.venv/bin/python race_tg_f04_recipe_point.py
可选：
    python race_tg_f04_recipe_point.py --base-url http://127.0.0.1:13811 \
        --user glaze01 --password glaze01

脚本三段：
  1) 并发双请求改【两个釉方点】：K-08 的 GZ-Amber-12（已结批，必须被封条闸 409）
     与 K-11 的 GZ-Jade-07（开放格，甲通道应 200）；
  2) 两支铅笔同轮并发改 K-11 同一釉方格（共享 round_id + 同一车道格标签）：
     恰一个胜方 200，一个败方 409 outcome=loser，且 /api/mes/mutex 留下败方痕；
     GZ-Amber-12 同格争用的确定性/线程级红测在 tests/tg_f04_point_race.py；
  3) 五页口径快照：窑车封条态、淋釉批次釉号不跟变、喷釉位不承接、回收釉不改桶、
     互斥车道败方留痕。

退出码 0 = 全部硬核对通过；非 0 = 有红项。
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

CAR_SEALED = "K-08"
AMBER = "GZ-Amber-12"
CAR_OPEN = "K-11"
JADE = "GZ-Jade-07"
JADE_TOGGLE = "GZ-Jade-08"
PAIL = "PAIL-L1-09"
BOOTH = "SP-02"

PENCIL_A = "铅笔-甲"
PENCIL_B = "铅笔-乙"
CODE_A = "GZ-Jade-19"
CODE_B = "GZ-Cobalt-19"


class Report:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.failures: list[str] = []

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        mark = "PASS" if ok else "FAIL"
        line = f"[{mark}] {name}" + (f" — {detail}" if detail else "")
        self.lines.append(line)
        print(line)
        if not ok:
            self.failures.append(name)

    def info(self, msg: str) -> None:
        self.lines.append(msg)
        print(msg)


def _login(client: httpx.Client, user: str, password: str, rep: Report) -> str | None:
    try:
        r = client.post("/api/login", json={"username": user, "password": password})
    except httpx.HTTPError as e:
        rep.check("登录/连通", False, f"无法连接服务：{e}")
        return None
    if r.status_code != 200:
        rep.check("登录", False, f"{r.status_code} {r.text[:200]}")
        return None
    token = r.json()["token"]
    rep.check(f"登录 {user}", True, "取得 X-Token")
    return token


def _get(client: httpx.Client, token: str, path: str) -> httpx.Response:
    return client.get(path, headers={"X-Token": token})


def _edit(client: httpx.Client, token: str, payload: dict[str, Any]) -> dict[str, Any]:
    r = client.post("/api/mes/recipes/edit", headers={"X-Token": token}, json=payload)
    try:
        body = r.json()
    except Exception:
        body = {}
    return {"status": r.status_code, "body": body}


def _concurrent_two(fn1, fn2) -> tuple[dict, dict]:
    """用 barrier 保证两个请求同一刻发出，在线程池里并发执行。"""
    barrier = threading.Barrier(2)

    def guarded(fn):
        barrier.wait(timeout=15)
        return fn()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(guarded, fn1)
        f2 = pool.submit(guarded, fn2)
        return f1.result(timeout=60), f2.result(timeout=60)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:13811")
    ap.add_argument("--user", default="glaze01")
    ap.add_argument("--password", default="glaze01")
    args = ap.parse_args()

    rep = Report()
    rep.info(f"=== race_tg_f04_recipe_point 并发双请求 · {args.base_url} · {time.strftime('%Y-%m-%d %H:%M:%S')} ===")

    with httpx.Client(base_url=args.base_url, timeout=30.0) as client:
        try:
            health = client.get("/api/health")
            if health.status_code != 200:
                rep.check("服务健康", False, f"HTTP {health.status_code}")
                return _finish(rep)
            rep.check("服务健康 /api/health", True, health.json().get("title", ""))
        except httpx.HTTPError as e:
            print(f"无法连接 {args.base_url}：{e}\n请先启动："
                  f"/workspace/.venv/bin/uvicorn app:app --host 127.0.0.1 --port 13811")
            return 2

        token = _login(client, args.user, args.password, rep)
        if not token:
            return _finish(rep)
        h = {"X-Token": token}

        # ---- 现场读取 ----
        r08 = _get(client, token, f"/api/mes/recipes?car={CAR_SEALED}")
        r11 = _get(client, token, f"/api/mes/recipes?car={CAR_OPEN}")
        if r08.status_code != 200 or r11.status_code != 200:
            rep.check("读取 K-08/K-11 釉方点", False, f"{r08.status_code}/{r11.status_code}")
            return _finish(rep)
        p08 = r08.json()["points"][0]
        p11 = r11.json()["points"][0]
        rep.info(f"现场：K-08 点#{p08['id']}={p08['glaze_pt']} sealed={p08['sealed']} "
                 f"封条={r08.json().get('seal', {}).get('seal_no')}；"
                 f"K-11 点#{p11['id']}={p11['glaze_pt']} sealed={p11['sealed']}")

        ts = time.strftime("%H%M%S")

        # ---- 阶段 1：并发双请求，同时改两个釉方点 ----
        rep.info("\n--- 阶段1：并发双请求改两个釉方点（K-08 已结批 / K-11 开放）---")
        k11_target = JADE_TOGGLE if p11["glaze_pt"] == JADE else JADE
        res08, res11 = _concurrent_two(
            lambda: _edit(client, token, {
                "car_no": CAR_SEALED, "point_id": p08["id"], "cell": p08["glaze_pt"],
                "new_glaze_pt": "GZ-Cobalt-09", "pencil": "并发脚本-改K08",
                "round_id": f"script-two-points-{ts}-k08",
            }),
            lambda: _edit(client, token, {
                "car_no": CAR_OPEN, "point_id": p11["id"], "cell": p11["glaze_pt"],
                "new_glaze_pt": k11_target, "pencil": "并发脚本-改K11",
                "round_id": f"script-two-points-{ts}-k11",
            }),
        )
        rep.info(f"K-08 改点响应：HTTP {res08['status']} body={res08['body']}")
        rep.info(f"K-11 改点响应：HTTP {res11['status']} body={res11['body']}")
        rep.check("双点并发·K-08 结批后改写被封条闸拒绝(409)",
                  res08["status"] == 409 and "封条" in str(res08["body"].get("error", "")),
                  f"status={res08['status']}")
        rep.check("双点并发·K-11 开放格改写成功(200)",
                  res11["status"] == 200 and res11["body"].get("point", {}).get("glaze_pt") == k11_target,
                  f"status={res11['status']} target={k11_target}")

        # K-08 正式釉号必须原样
        after08 = _get(client, token, f"/api/mes/recipes?car={CAR_SEALED}").json()
        rep.check("K-08 正式釉方点零改（仍 GZ-Amber-12）",
                  after08["points"][0]["glaze_pt"] == AMBER,
                  f"实际={after08['points'][0]['glaze_pt']}")

        # ---- 阶段 2：两支铅笔同轮并发改 K-11 同一格（车道败方留痕）----
        rep.info("\n--- 阶段2：两支铅笔同时改 K-11 同一釉方格（共享 round）---")
        cur11 = _get(client, token, f"/api/mes/recipes?car={CAR_OPEN}").json()
        cell11 = cur11["points"][0]["glaze_pt"]
        race_round = f"script-amber-race-{ts}"
        rep.info(f"争用车道格标签：{CAR_OPEN}:{cell11}；round={race_round}；"
                 f"{PENCIL_A}→{CODE_A} / {PENCIL_B}→{CODE_B}")
        ra, rb = _concurrent_two(
            lambda: _edit(client, token, {
                "car_no": CAR_OPEN, "point_id": p11["id"], "cell": cell11,
                "new_glaze_pt": CODE_A, "pencil": PENCIL_A, "round_id": race_round,
            }),
            lambda: _edit(client, token, {
                "car_no": CAR_OPEN, "point_id": p11["id"], "cell": cell11,
                "new_glaze_pt": CODE_B, "pencil": PENCIL_B, "round_id": race_round,
            }),
        )
        rep.info(f"{PENCIL_A} 响应：HTTP {ra['status']} body={ra['body']}")
        rep.info(f"{PENCIL_B} 响应：HTTP {rb['status']} body={rb['body']}")

        def _is_winner(r):
            return r["status"] == 200 and r["body"].get("outcome") == "winner" or (
                r["status"] == 200 and r["body"].get("ok") is True and r["body"].get("lane", {}).get("outcome") == "winner"
            )

        def _is_loser(r):
            return r["status"] == 409 and r["body"].get("outcome") == "loser"

        win_res = ra if _is_winner(ra) else (rb if _is_winner(rb) else None)
        lose_res = rb if _is_loser(rb) else (ra if _is_loser(ra) else None)
        rep.check("同格争用·恰一个胜方(200)", win_res is not None,
                  f"ra={ra['status']}/{ra['body'].get('outcome') or ra['body'].get('lane',{}).get('outcome')} "
                  f"rb={rb['status']}/{rb['body'].get('outcome') or rb['body'].get('lane',{}).get('outcome')}")
        rep.check("同格争用·恰一个败方(409 loser)", lose_res is not None,
                  f"ra={ra['status']} rb={rb['status']}")
        if win_res and lose_res:
            win_name = win_res["body"].get("winner") or win_res["body"].get("lane", {}).get("winner")
            lose_body = lose_res["body"]
            rep.check("败方结果携带 winner/loser",
                      lose_body.get("winner") == win_name and lose_body.get("loser") in (PENCIL_A, PENCIL_B),
                      f"winner={lose_body.get('winner')} loser={lose_body.get('loser')}")
            winning_code = CODE_A if win_name == PENCIL_A else CODE_B
            final11 = _get(client, token, f"/api/mes/recipes?car={CAR_OPEN}").json()["points"][0]["glaze_pt"]
            rep.check("正式点只落胜方色号", final11 == winning_code,
                      f"final={final11} expected_winner_code={winning_code}")

            mutex = _get(client, token, "/api/mes/mutex").json()
            marks = mutex.get("items", [])
            mark = next((m for m in marks
                         if m.get("lock_name") == f"recipe-point:{CAR_OPEN}:{cell11}"
                         and m.get("winner") == win_name
                         and m.get("loser") == lose_body.get("loser")), None)
            rep.check("互斥车道服务留下败方痕（/api/mes/mutex）", mark is not None,
                      f"marks={[(m.get('lock_name'), m.get('winner'), m.get('loser')) for m in marks[:5]]}")

        # ---- 阶段 3：五页口径快照 ----
        rep.info("\n--- 阶段3：五页口径快照 ---")
        cars = _get(client, token, "/api/mes/cars").json()["items"]
        k08car = next(c for c in cars if c["car_no"] == CAR_SEALED)
        rep.check("窑车页·K-08 显示有效封条且 recipe_editable=False（非假绿）",
                  k08car.get("seal", {}).get("status") == "sealed" and k08car.get("recipe_editable") is False,
                  f"seal={k08car.get('seal_label')}")

        runs = _get(client, token, f"/api/mes/runs?car={CAR_SEALED}").json()["items"]
        tg01 = next(r for r in runs if r["run_no"] == "TG-2026-1204-01")
        rep.check("淋釉批次页·TG-2026-1204-01 釉号仍 GZ-Amber-12（不跟改方变）",
                  tg01["glaze_code"] == AMBER, f"glaze_code={tg01['glaze_code']}")
        detail = _get(client, token, "/api/mes/runs/1").json()
        rep.check("批次明细·封条随车釉号与批次釉号一致",
                  detail["run"]["glaze_code"] == AMBER and detail["seal"]["glaze_code"] == AMBER,
                  f"run={detail['run']['glaze_code']} seal={detail['seal']['glaze_code']}")

        reclaim = _get(client, token, "/api/mes/reclaim").json()["items"]
        rc01 = next(b for b in reclaim if b["batch_no"] == "RC-TG-01")
        rep.check("回收釉页·RC-TG-01 桶号仍 PAIL-L1-09（回收釉不改桶）",
                  rc01["pail_no"] == PAIL, f"pail={rc01['pail_no']}")

        booths = _get(client, token, "/api/mes/booths").json()["items"]
        sp02 = next(b for b in booths if b["booth_code"] == BOOTH)
        rep.check("喷釉位页·SP-02 仍对中且占用为空（喷釉位不承接改方）",
                  sp02["gun_centered"] == 1 and (sp02.get("holder") or "") == "",
                  f"gun_centered={sp02['gun_centered']} holder={sp02.get('holder')!r}")

        # 登录席位边界：kiln01 越权直接改格必须 403
        lead_token = _login(client, "kiln01", "kiln01", rep)
        if lead_token:
            r_lead = _edit(client, lead_token, {
                "car_no": CAR_SEALED, "point_id": p08["id"], "cell": AMBER,
                "new_glaze_pt": "GZ-Cobalt-09", "pencil": "窑操班长",
            })
            rep.check("登录页·窑操班长 kiln01 直接改格被 403 判越权",
                       r_lead["status"] == 403 and "无权" in str(r_lead["body"].get("error", "")),
                       f"status={r_lead['status']} error={r_lead['body'].get('error')}")

    return _finish(rep)


def _finish(rep: Report) -> int:
    print("\n=== 汇总 ===")
    if rep.failures:
        print(f"红项 {len(rep.failures)} 个：")
        for f in rep.failures:
            print(f"  - {f}")
        print("结论：并发/封条/五页口径存在红项，需按 tests/tg_f04_*.py 红测门排查。")
        return 1
    print("全部硬核对通过：K-08 封条未撕釉方格只读；双点并发各按口径落位；"
          "同格争用败方留痕；五页下游口径未被改方带动。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
