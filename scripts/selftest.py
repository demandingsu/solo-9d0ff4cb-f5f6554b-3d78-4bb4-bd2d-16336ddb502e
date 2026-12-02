#!/usr/bin/env python3
"""端到端自测：对运行中的 FastAPI 服务走一遍题面场景。

覆盖：
1. 两种补听单（总时长最短 / 连续块数最少）在零进度、中期、迟到上报后；
2. 乱序 + 重叠上报的合并；
3. 越界上报被退回且进度照旧（含批量原子性、反向区间）；
4. 迟到的上报计入下一次取单，并验证块数并列取更短；
5. 换轨（中文 -> 英文）后两轨进度独立、半段不拼接；
6. 全部听齐返回空单。

用法：
    python3 scripts/selftest.py [BASE_URL]
默认 BASE_URL=http://127.0.0.1:8000，也可用环境变量 BASE_URL。
退出码 0 表示全部通过。
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

ZH = "tr-bianzhong-zh"
EN = "tr-bianzhong-en"

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
if len(sys.argv) > 1:
    BASE_URL = sys.argv[1].rstrip("/")

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        FAILURES.append(f"{name} :: {detail}")
        print(f"  ❌ {name}  {detail}")


def request(method: str, path: str, body=None, *, expect_error: bool = False):
    url = BASE_URL + path
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"raw": raw}
        if not expect_error:
            raise AssertionError(f"{method} {path} -> HTTP {exc.code}: {raw[:500]}")
        return exc.code, payload


def wait_for_health(timeout_s: int = 40) -> None:
    deadline = time.time() + timeout_s
    last = None
    while time.time() < deadline:
        try:
            status, payload = request("GET", "/api/health")
            if status == 200 and payload.get("status") == "ok":
                print(f"服务就绪：{BASE_URL}（version={payload.get('version')}）")
                return
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(1)
    raise SystemExit(f"服务在 {timeout_s}s 内未就绪：{last}")


def print_plan(title: str, plan: dict) -> None:
    if plan.get("empty"):
        print(f"    {title}: 空单（已听齐）")
        return
    blocks = " | ".join(
        f"块{b['block_no']}=第{'、'.join(map(str, b['segment_nos']))}段/{b['duration_ms']}ms"
        for b in plan["blocks"]
    )
    print(
        f"    {title}: 段号=[{', '.join(map(str, plan['segment_nos']))}] "
        f"总时长={plan['total_duration_ms']}ms "
        f"块数={plan['block_count']}  ({blocks})"
    )


def makeup(sid: str, track: str) -> dict:
    status, payload = request(
        "GET",
        f"/api/makeup-list?session_id={urllib.parse.quote(sid)}&track_id={track}",
    )
    assert status == 200
    return payload


def progress(sid: str, track: str) -> dict:
    status, payload = request(
        "GET", f"/api/progress/{urllib.parse.quote(sid)}/tracks/{track}"
    )
    assert status == 200
    return payload


def report(sid: str, track: str, intervals, *, shorthand=None,
           version=None, expect_error=False):
    body = {"session_id": sid, "track_id": track}
    if shorthand is not None:
        body["start_ms"], body["end_ms"] = shorthand
    else:
        body["intervals"] = intervals
    if version is not None:
        body["version"] = version
    return request("POST", "/api/progress/reports", body, expect_error=expect_error)


def main() -> int:
    wait_for_health()
    sid = "selftest-" + uuid.uuid4().hex[:10]
    print(f"\n=== 自测会话：{sid} ===")

    # ---- 场景 1：零进度，两种补听单不同 ----
    print("\n[1] 中文轨零进度：两种补听单（样例目录手算期望）")
    d0 = makeup(sid, ZH)
    print_plan("最短时长单", d0["shortest_duration"])
    print_plan("最少块数单", d0["min_blocks"])
    check("最短时长单 = [2,4,6] / 50000ms / 3块",
          d0["shortest_duration"]["segment_nos"] == [2, 4, 6]
          and d0["shortest_duration"]["total_duration_ms"] == 50000
          and d0["shortest_duration"]["block_count"] == 3,
          json.dumps(d0["shortest_duration"], ensure_ascii=False))
    check("最少块数单 = [3,4,5,6,7] / 60000ms / 1块",
          d0["min_blocks"]["segment_nos"] == [3, 4, 5, 6, 7]
          and d0["min_blocks"]["total_duration_ms"] == 60000
          and d0["min_blocks"]["block_count"] == 1,
          json.dumps(d0["min_blocks"], ensure_ascii=False))

    # ---- 场景 2：乱序 + 重叠上报，覆盖第 1、2 段 ----
    print("\n[2] 乱序重叠上报（3 条区间），应合并覆盖第 1、2 段")
    st, resp = report(sid, ZH, [
        {"start_ms": 18000, "end_ms": 26000},
        {"start_ms": 0, "end_ms": 10000},
        {"start_ms": 10000, "end_ms": 20000},
    ])
    check("上报返回 201", st == 201, str(st))
    p = resp["progress"]
    check("合并区间为 [0,26000)", p["merged_intervals"] == [
        {"start_ms": 0, "end_ms": 26000}], str(p["merged_intervals"]))
    check("整段听过 = [1,2]", p["heard_segment_nos"] == [1, 2],
          str(p["heard_segment_nos"]))
    check("已听要点 = [1,2,3]，未听 = [4,5,6]",
          p["heard_point_nos"] == [1, 2, 3]
          and p["unheard_point_nos"] == [4, 5, 6],
          f"{p['heard_point_nos']} / {p['unheard_point_nos']}")

    d1 = makeup(sid, ZH)
    print_plan("最短时长单", d1["shortest_duration"])
    print_plan("最少块数单", d1["min_blocks"])
    check("中期最短单 = [4,6] / 34000ms / 2块",
          d1["shortest_duration"]["segment_nos"] == [4, 6]
          and d1["shortest_duration"]["total_duration_ms"] == 34000
          and d1["shortest_duration"]["block_count"] == 2)
    check("中期最少块单 = [4,5,6] / 42000ms / 1块（衔接段5）",
          d1["min_blocks"]["segment_nos"] == [4, 5, 6]
          and d1["min_blocks"]["total_duration_ms"] == 42000
          and d1["min_blocks"]["block_count"] == 1)

    # ---- 场景 3：越界 / 非法上报退回，进度照旧 ----
    print("\n[3] 越界与非法上报应被退回，既有进度不变")
    before = progress(sid, ZH)
    count_before = len(before["raw_intervals"])
    st, err = report(sid, ZH, None, shorthand=(100000, 105000), expect_error=True)
    check("越界（end=105000 > 轨长104000）返回 422", st == 422, str(st))
    check("错误码 interval_out_of_bounds",
          err.get("detail", {}).get("code") == "interval_out_of_bounds",
          json.dumps(err, ensure_ascii=False)[:300])

    st, err = report(sid, ZH, [
        {"start_ms": 32000, "end_ms": 40000},
        {"start_ms": 0, "end_ms": 999999},
    ], expect_error=True)
    check("批量中混入越界 -> 整批 422 且 accepted_count=0",
          st == 422 and err.get("detail", {}).get("accepted_count") == 0,
          json.dumps(err, ensure_ascii=False)[:300])

    st, _ = report(sid, ZH, None, shorthand=(5000, 5000), expect_error=True)
    check("零长度/反向区间返回 422", st == 422, str(st))

    after = progress(sid, ZH)
    check("退回后原始区间条数不变", len(after["raw_intervals"]) == count_before,
          f"{count_before} -> {len(after['raw_intervals'])}")
    check("退回后已听段仍为 [1,2]", after["heard_segment_nos"] == [1, 2],
          str(after["heard_segment_nos"]))

    # ---- 场景 4：迟到的上报计入下次取单 + 并列取短 ----
    print("\n[4] 迟到上报：补全第 4 段（发生在首次取单之后）")
    st, resp = report(sid, ZH, [
        {"start_ms": 40000, "end_ms": 52000},
        {"start_ms": 32000, "end_ms": 40000},
    ])
    check("迟到上报接受 201", st == 201, str(st))
    check("第4段并入后已听段 = [1,2,4]",
          resp["progress"]["heard_segment_nos"] == [1, 2, 4],
          str(resp["progress"]["heard_segment_nos"]))

    d2 = makeup(sid, ZH)
    print_plan("迟到后最短单", d2["shortest_duration"])
    print_plan("迟到后最少块单", d2["min_blocks"])
    check("未听要点收敛为 [6]", d2["unheard_point_nos"] == [6],
          str(d2["unheard_point_nos"]))
    check("两种单都取第6段（14s）而非第8段（18s）",
          d2["shortest_duration"]["segment_nos"] == [6]
          and d2["min_blocks"]["segment_nos"] == [6]
          and d2["min_blocks"]["total_duration_ms"] == 14000,
          json.dumps(d2["min_blocks"], ensure_ascii=False))
    check("块数并列取更短：最少块单 block_count=1",
          d2["min_blocks"]["block_count"] == 1)

    # ---- 场景 5：换轨到英文，独立进度 ----
    print("\n[5] 换语言到英文轨：同会话、独立进度")
    den0 = makeup(sid, EN)
    print_plan("EN 最短时长单", den0["shortest_duration"])
    print_plan("EN 最少块数单", den0["min_blocks"])
    check("英文零进度最短单 = [1,3,5] / 46000ms",
          den0["shortest_duration"]["segment_nos"] == [1, 3, 5]
          and den0["shortest_duration"]["total_duration_ms"] == 46000)
    check("英文零进度最少块单 = [1,2,3,4,5] / 70000ms / 1块",
          den0["min_blocks"]["segment_nos"] == [1, 2, 3, 4, 5]
          and den0["min_blocks"]["total_duration_ms"] == 70000
          and den0["min_blocks"]["block_count"] == 1)

    st, en_resp = report(sid, EN, [
        {"start_ms": 0, "end_ms": 12000},    # 完整 E1
        {"start_ms": 12000, "end_ms": 20000},  # E2 仅前 8s（E2 终于 26000）
    ])
    check("英文上报 201", st == 201)
    check("英文仅第1段整段听过，第2段半段不算",
          en_resp["progress"]["heard_segment_nos"] == [1],
          str(en_resp["progress"]["heard_segment_nos"]))
    zh_now = progress(sid, ZH)
    check("中文轨进度不受英文上报影响（仍 [1,2,4]）",
          zh_now["heard_segment_nos"] == [1, 2, 4],
          str(zh_now["heard_segment_nos"]))

    den1 = makeup(sid, EN)
    print_plan("EN 补 E1 后最短单", den1["shortest_duration"])
    print_plan("EN 补 E1 后最少块单", den1["min_blocks"])
    check("EN 听 E1 后最短单 = [3,5] / 34000ms / 2块",
          den1["shortest_duration"]["segment_nos"] == [3, 5]
          and den1["shortest_duration"]["total_duration_ms"] == 34000
          and den1["shortest_duration"]["block_count"] == 2)
    check("EN 听 E1 后最少块单 = [3,4,5] / 44000ms / 1块",
          den1["min_blocks"]["segment_nos"] == [3, 4, 5]
          and den1["min_blocks"]["total_duration_ms"] == 44000
          and den1["min_blocks"]["block_count"] == 1)

    # ---- 场景 6：中文全部听齐 -> 空单 ----
    print("\n[6] 中文轨跨段大区间补全剩余音段 -> 空单")
    st, _ = report(sid, ZH, [{"start_ms": 26000, "end_ms": 104000}])
    check("跨段上报 201", st == 201)
    d3 = makeup(sid, ZH)
    check("all_heard=True", d3["all_heard"] is True)
    check("最短时长单为空", d3["shortest_duration"]["empty"] is True
          and d3["shortest_duration"]["segment_nos"] == [])
    check("最少块数单为空", d3["min_blocks"]["empty"] is True
          and d3["min_blocks"]["block_count"] == 0)

    # ---- 场景 7：换录发版 + 版号语义（在英文轨上做，中文轨保留上面进度） ----
    print("\n[7] 换录英文第 3 段并发布新版剪辑表（版号 1 -> 2）")
    st, versions = request("GET", f"/api/tracks/{EN}/versions")
    check("英文轨初始现行版号 = 1", versions["current_version"] == 1,
          json.dumps(versions, ensure_ascii=False)[:200])

    # 先让英文轨在新会话里听完初版第 1、2 段（E1 12s、E2 14s）。
    v1_sid = "selftest-ver-" + uuid.uuid4().hex[:10]
    st, resp = report(v1_sid, EN, [{"start_ms": 0, "end_ms": 26000}], version=1)
    check("按初版上报 E1+E2 返回 201", st == 201, str(st))
    check("初版听得段 = [1,2]", resp["progress"]["heard_segment_nos"] == [1, 2],
          str(resp["progress"]["heard_segment_nos"]))

    # 发布：换录 E3（18s -> 10s，要点改为 3,4），其余沿用。
    st, pub = request("POST", f"/api/tracks/{EN}/publish", {
        "expected_version": 1,
        "replacements": [{"segment_no": 3, "duration_ms": 10000,
                          "point_nos": [3, 4]}],
    })
    check("发布新版本返回 201", st == 201, json.dumps(pub, ensure_ascii=False)[:300])
    check("本次发布的换录段 = [3]，沿用段 = [1,2,4,5,6,7]",
          pub.get("replaced_segment_nos") == [3]
          and pub.get("kept_segment_nos") == [1, 2, 4, 5, 6, 7],
          json.dumps(pub, ensure_ascii=False)[:300])
    check("新版现行版号 = 2", pub.get("current_version") == 2, str(pub.get("current_version")))
    check("换录后轨长 = 105000 - 18000 + 10000 = 97000",
          pub.get("total_duration_ms") == 97000, str(pub.get("total_duration_ms")))

    # 目录（/api/catalog）与音轨详情显示现行版号。
    st, catalog = request("GET", "/api/catalog")
    en_track = [t for ex in catalog["exhibits"] for t in ex["tracks"] if t["id"] == EN][0]
    check("目录显示英文轨现行版号 = 2", en_track.get("version") == 2,
          str(en_track.get("version")))
    check("目录时间轴已按新版重排（E4 起点从 44000 前移到 36000）",
          en_track["segments"][3]["start_ms"] == 36000,
          str(en_track["segments"][3]))

    # 新版进度：沿用的 E1/E2 已播部分搬移过来；换录的 E3 从零计。
    st, v2_old = request(
        "GET", f"/api/progress/{urllib.parse.quote(v1_sid)}/tracks/{EN}?version=2"
    )
    check("新版沿用段 E1/E2 仍算听过、E3 从零",
          v2_old["heard_segment_nos"] == [1, 2],
          str(v2_old["heard_segment_nos"]))
    st, v1_state = request(
        "GET", f"/api/progress/{urllib.parse.quote(v1_sid)}/tracks/{EN}?version=1"
    )
    check("旧版记录原样保留、仍按初版时间轴计算",
          v1_state["version"] == 1
          and v1_state["heard_segment_nos"] == [1, 2]
          and v1_state["track"]["total_duration_ms"] == 105000,
          json.dumps(v1_state["heard_segment_nos"]))

    # 旧版上报：换版后旧机继续上报初版 [26000,44000)（E3 的 18s），按初版校验通过。
    st, old_rep = report(v1_sid, EN, [{"start_ms": 26000, "end_ms": 44000}], version=1)
    check("换版后按旧版上报返回 201", st == 201, str(st))
    check("旧版上报在旧版进度里计入 E3", old_rep["progress"]["heard_segment_nos"]
          == [1, 2, 3], str(old_rep["progress"]["heard_segment_nos"]))
    # 同一区间标成新版则越界（新版 E3 只有 10s，区间 18000ms 但总长 97000 内合法？）
    # 新版总长 97000，[26000,44000) 未越界，但覆盖的是新版 E3/E4 的一部分。
    st, _ = report(v1_sid, EN, [{"start_ms": 26000, "end_ms": 44000}], version=2)
    check("同一区间按新版也接受（新版总长内）", st == 201, str(st))

    # 旧版晚到上报投影进新版：旧版 E4 [44000,54000) 在新版对应 E4 [36000,46000)。
    st, _ = report(v1_sid, EN, [{"start_ms": 44000, "end_ms": 54000}], version=1)
    check("旧机补报初版 E4 返回 201", st == 201)
    st, cur_state = request(
        "GET", f"/api/progress/{urllib.parse.quote(v1_sid)}/tracks/{EN}"
    )
    check("现行版中投影出 E4（整段听过）", 4 in cur_state["heard_segment_nos"],
          str(cur_state["heard_segment_nos"]))
    check("现行版计算包含旧版来源条数",
          "1" in cur_state["interval_source_counts"],
          json.dumps(cur_state["interval_source_counts"]))

    # 跨段上报：在新版时间轴上一条区间覆盖 E5+E6。
    # 新版：E1[0,12000) E2[12000,26000) E3[26000,36000) E4[36000,46000)
    #       E5[46000,62000) E6[62000,82000) E7[82000,97000)
    st, cross = report(v1_sid, EN, [{"start_ms": 46000, "end_ms": 82000}], version=2)
    check("新版跨段上报 201", st == 201, str(st))
    check("跨段区间整段覆盖 E5、E6（E3 由先前新版上报覆盖）",
          cross["progress"]["heard_segment_nos"] == [1, 2, 3, 4, 5, 6],
          str(cross["progress"]["heard_segment_nos"]))

    # 发布请求过期：用旧版号 1 再发布 -> 409 且整次退回。
    st, stale = request("POST", f"/api/tracks/{EN}/publish", {
        "expected_version": 1,
        "replacements": [{"segment_no": 4, "duration_ms": 5000, "point_nos": [5]}],
    }, expect_error=True)
    check("过期发布返回 409 publish_version_stale", st == 409
          and stale["detail"]["code"] == "publish_version_stale",
          json.dumps(stale, ensure_ascii=False)[:200])
    st, ver_after = request("GET", f"/api/tracks/{EN}/versions")
    check("过期发布后现行版仍为 2、版本历史未变",
          ver_after["current_version"] == 2
          and [v["version"] for v in ver_after["versions"]] == [1, 2],
          json.dumps([v["version"] for v in ver_after["versions"]]))

    # 内容无效：要点 9 不存在 -> 422 且整次退回。
    st, invalid = request("POST", f"/api/tracks/{EN}/publish", {
        "expected_version": 2,
        "replacements": [{"segment_no": 4, "duration_ms": 5000, "point_nos": [9]}],
    }, expect_error=True)
    check("无效内容发布返回 422 invalid_publish_content", st == 422
          and invalid["detail"]["code"] == "invalid_publish_content"
          and invalid["detail"]["rejected"][0]["reasons"] == ["point_nos_unknown"],
          json.dumps(invalid, ensure_ascii=False)[:200])
    st, ver_after2 = request("GET", f"/api/tracks/{EN}/versions")
    check("无效发布后现行版仍为 2", ver_after2["current_version"] == 2,
          str(ver_after2["current_version"]))
    st, prog_after = request(
        "GET", f"/api/progress/{urllib.parse.quote(v1_sid)}/tracks/{EN}"
    )
    check("退回的两次发布没有改动现行版进度",
          prog_after["heard_segment_nos"] == [1, 2, 3, 4, 5, 6],
          str(prog_after["heard_segment_nos"]))

    # 换录段即使时长/要点相同也从零计：发布把 E5 以相同内容再换录一次。
    st, pub3 = request("POST", f"/api/tracks/{EN}/publish", {
        "expected_version": 2,
        "replacements": [{"segment_no": 5, "duration_ms": 16000,
                          "point_nos": [5, 6]}],
    })
    check("相同内容换录发布 201", st == 201)
    st, v3_state = request(
        "GET", f"/api/progress/{urllib.parse.quote(v1_sid)}/tracks/{EN}"
    )
    check("相同内容换录的 E5 在新版从零计", 5 not in v3_state["heard_segment_nos"],
          str(v3_state["heard_segment_nos"]))
    check("其余沿用段进度保留（E6 仍在）", 6 in v3_state["heard_segment_nos"],
          str(v3_state["heard_segment_nos"]))

    # ---- 汇总 ----
    print(f"\n=== 结果：{PASS} 项通过，{FAIL} 项失败 ===")
    if FAIL:
        print("失败项：")
        for item in FAILURES:
            print(" -", item)
        return 1
    print("全部自测通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
