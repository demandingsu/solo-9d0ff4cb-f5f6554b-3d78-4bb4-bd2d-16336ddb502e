"""HTTP 端到端测试：覆盖题面全部关键行为。

使用 TestClient + 临时 SQLite（见 conftest），会话 ID 全部唯一，
不依赖 demo 种子的可变状态；demo 种子只做只读断言。
"""

import uuid

ZH = "tr-bianzhong-zh"
EN = "tr-bianzhong-en"


def test_health_docs_and_openapi(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    docs = client.get("/docs")
    assert docs.status_code == 200
    assert "swagger" in docs.text.lower()

    home = client.get("/")
    assert home.status_code == 200
    assert "补听单" in home.text

    spec = client.get("/openapi.json").json()
    assert "/api/makeup-list" in spec["paths"]
    assert "/api/progress/reports" in spec["paths"]


def test_catalog_is_two_tracks_of_at_most_16_contiguous_segments(client):
    data = client.get("/api/catalog").json()
    exhibits = data["exhibits"]
    assert len(exhibits) == 1
    ex = exhibits[0]
    assert len(ex["tracks"]) == 2
    for track in ex["tracks"]:
        segs = track["segments"]
        assert 1 <= len(segs) <= 16
        cursor = 0
        for ordinal, seg in enumerate(segs, start=1):
            assert seg["no"] == ordinal
            assert seg["start_ms"] == cursor
            assert seg["end_ms"] == cursor + seg["duration_ms"]
            assert seg["point_nos"]
            cursor = seg["end_ms"]
        assert cursor == track["total_duration_ms"]


def test_demo_seed_state_and_two_lists(client):
    """demo 种子：乱序重叠区间合并后听完第 1、2 段。"""
    r = client.get("/api/makeup-list", params={"session_id": "demo", "track_id": ZH})
    assert r.status_code == 200
    d = r.json()
    assert d["heard_segment_nos"] == [1, 2]
    assert d["heard_point_nos"] == [1, 2, 3]
    assert d["unheard_point_nos"] == [4, 5, 6]

    shortest = d["shortest_duration"]
    min_blocks = d["min_blocks"]
    assert shortest["segment_nos"] == [4, 6]
    assert shortest["total_duration_ms"] == 34_000
    assert shortest["block_count"] == 2
    assert [b["segment_nos"] for b in shortest["blocks"]] == [[4], [6]]

    assert min_blocks["segment_nos"] == [4, 5, 6]
    assert min_blocks["total_duration_ms"] == 42_000
    assert min_blocks["block_count"] == 1
    assert min_blocks["blocks"][0]["duration_ms"] == 42_000


def test_full_scenario_two_lists_late_report_bad_report_switch_track(client):
    sid = "pytest-e2e-" + uuid.uuid4().hex[:8]

    # 1) 全新会话、中文轨零进度：两种单都应为全要点覆盖，且答案不同。
    d0 = client.get(
        "/api/makeup-list", params={"session_id": sid, "track_id": ZH}
    ).json()
    assert d0["all_heard"] is False
    assert d0["shortest_duration"]["segment_nos"] == [2, 4, 6]
    assert d0["shortest_duration"]["total_duration_ms"] == 50_000
    assert d0["shortest_duration"]["block_count"] == 3
    assert d0["min_blocks"]["segment_nos"] == [3, 4, 5, 6, 7]
    assert d0["min_blocks"]["total_duration_ms"] == 60_000
    assert d0["min_blocks"]["block_count"] == 1

    # 2) 乱序 + 重叠批量上报，合并覆盖第 1、2 段。
    r = client.post(
        "/api/progress/reports",
        json={
            "session_id": sid,
            "track_id": ZH,
            "intervals": [
                {"start_ms": 18_000, "end_ms": 26_000},
                {"start_ms": 0, "end_ms": 10_000},
                {"start_ms": 10_000, "end_ms": 20_000},
            ],
        },
    )
    assert r.status_code == 201, r.text
    progress = r.json()["progress"]
    assert progress["heard_segment_nos"] == [1, 2]
    assert progress["merged_intervals"] == [{"start_ms": 0, "end_ms": 26_000}]

    d1 = client.get(
        "/api/makeup-list", params={"session_id": sid, "track_id": ZH}
    ).json()
    assert d1["unheard_point_nos"] == [4, 5, 6]
    assert d1["shortest_duration"]["segment_nos"] == [4, 6]
    assert d1["min_blocks"]["segment_nos"] == [4, 5, 6]

    # 3) 越界上报：整批退回，进度照旧（仍 3 条原始区间）。
    bad = client.post(
        "/api/progress/reports",
        json={
            "session_id": sid,
            "track_id": ZH,
            "start_ms": 100_000,
            "end_ms": 105_000,  # 中文轨总长 104000
        },
    )
    assert bad.status_code == 422
    assert bad.json()["detail"]["code"] == "interval_out_of_bounds"

    bad_batch = client.post(
        "/api/progress/reports",
        json={
            "session_id": sid,
            "track_id": ZH,
            "intervals": [
                {"start_ms": 32_000, "end_ms": 40_000},
                {"start_ms": 0, "end_ms": 999_999},
            ],
        },
    )
    assert bad_batch.status_code == 422
    assert bad_batch.json()["detail"]["accepted_count"] == 0

    reversed_bad = client.post(
        "/api/progress/reports",
        json={"session_id": sid, "track_id": ZH, "start_ms": 5_000, "end_ms": 5_000},
    )
    assert reversed_bad.status_code == 422

    prog = client.get(
        f"/api/progress/{sid}/tracks/{ZH}"
    ).json()
    assert len(prog["raw_intervals"]) == 3
    assert prog["heard_segment_nos"] == [1, 2]

    # 4) 迟到的上报：在第一次取单之后补全第 4 段（两条相接区间乱序提交）。
    late = client.post(
        "/api/progress/reports",
        json={
            "session_id": sid,
            "track_id": ZH,
            "intervals": [
                {"start_ms": 40_000, "end_ms": 52_000},
                {"start_ms": 32_000, "end_ms": 40_000},
            ],
        },
    )
    assert late.status_code == 201
    d2 = client.get(
        "/api/makeup-list", params={"session_id": sid, "track_id": ZH}
    ).json()
    assert d2["heard_segment_nos"] == [1, 2, 4]
    assert d2["unheard_point_nos"] == [6]
    # 只剩要点 6：第6段 14s 与第8段 18s 都是单块；块数并列 -> 取更短的第6段。
    assert d2["shortest_duration"]["segment_nos"] == [6]
    assert d2["shortest_duration"]["total_duration_ms"] == 14_000
    assert d2["min_blocks"]["segment_nos"] == [6]
    assert d2["min_blocks"]["total_duration_ms"] == 14_000
    assert d2["min_blocks"]["block_count"] == 1

    only_blocks = client.get(
        "/api/makeup-list",
        params={"session_id": sid, "track_id": ZH, "objective": "blocks"},
    ).json()
    assert only_blocks["objective"] == "blocks"
    assert only_blocks["list"]["segment_nos"] == [6]

    # 5) 换语言到英文轨：同一会话、英文零进度，得到英文自己的两种单。
    den0 = client.get(
        "/api/makeup-list", params={"session_id": sid, "track_id": EN}
    ).json()
    assert den0["shortest_duration"]["segment_nos"] == [1, 3, 5]
    assert den0["shortest_duration"]["total_duration_ms"] == 46_000
    assert den0["min_blocks"]["segment_nos"] == [1, 2, 3, 4, 5]
    assert den0["min_blocks"]["total_duration_ms"] == 70_000

    # 英文轨：整段听完第 1 段，第 2 段只听了前 8s（[12000,20000)，段2终于26000）。
    en_report = client.post(
        "/api/progress/reports",
        json={
            "session_id": sid,
            "track_id": EN,
            "intervals": [
                {"start_ms": 0, "end_ms": 12_000},
                {"start_ms": 12_000, "end_ms": 20_000},
            ],
        },
    )
    assert en_report.status_code == 201
    en_prog = en_report.json()["progress"]
    assert en_prog["heard_segment_nos"] == [1]
    assert en_prog["unheard_point_nos"] == [3, 4, 5, 6]

    # 中文轨进度不受英文上报影响（两轨独立，半段不拼接）。
    zh_prog = client.get(f"/api/progress/{sid}/tracks/{ZH}").json()
    assert zh_prog["heard_segment_nos"] == [1, 2, 4]

    den1 = client.get(
        "/api/makeup-list", params={"session_id": sid, "track_id": EN}
    ).json()
    assert den1["shortest_duration"]["segment_nos"] == [3, 5]
    assert den1["shortest_duration"]["total_duration_ms"] == 34_000
    assert den1["min_blocks"]["segment_nos"] == [3, 4, 5]
    assert den1["min_blocks"]["total_duration_ms"] == 44_000

    # 6) 中文轨一次上报 [26000,104000) 横跨剩余各段 -> 全部听齐 -> 空单。
    finish = client.post(
        "/api/progress/reports",
        json={
            "session_id": sid,
            "track_id": ZH,
            "intervals": [{"start_ms": 26_000, "end_ms": 104_000}],
        },
    )
    assert finish.status_code == 201
    d3 = client.get(
        "/api/makeup-list", params={"session_id": sid, "track_id": ZH}
    ).json()
    assert d3["all_heard"] is True
    assert d3["unheard_point_nos"] == []
    assert d3["shortest_duration"]["empty"] is True
    assert d3["shortest_duration"]["segment_nos"] == []
    assert d3["min_blocks"]["empty"] is True
    assert d3["min_blocks"]["block_count"] == 0


def test_exhibit_makeup_endpoint_returns_both_tracks(client):
    sid = "pytest-ex-" + uuid.uuid4().hex[:8]
    r = client.get(f"/api/sessions/{sid}/exhibits/ex-bianzhong/makeup")
    assert r.status_code == 200
    data = r.json()
    assert [t["track_id"] for t in data["tracks"]] == [ZH, EN]
    for t in data["tracks"]:
        assert "shortest_duration" in t and "min_blocks" in t


def test_session_crud_delete_and_reset(client):
    sid = "pytest-sess-" + uuid.uuid4().hex[:8]
    r = client.post("/api/sessions", json={"id": sid, "label": "测试会话"})
    assert r.status_code == 201
    assert r.json()["id"] == sid

    conflict = client.post("/api/sessions", json={"id": sid})
    assert conflict.status_code == 409

    rep = client.post(
        "/api/progress/reports",
        json={"session_id": sid, "track_id": ZH, "start_ms": 0, "end_ms": 10_000},
    )
    assert rep.status_code == 201
    assert rep.json()["inserted_count"] == 1

    deleted = client.delete(f"/api/progress/{sid}/tracks/{ZH}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted_intervals"] == 1

    client.post(
        "/api/progress/reports",
        json={"session_id": sid, "track_id": ZH, "start_ms": 0, "end_ms": 10_000},
    )
    reset = client.post(f"/api/sessions/{sid}/reset")
    assert reset.status_code == 200
    assert reset.json()["deleted_intervals"] == 1

    sessions = client.get("/api/sessions").json()["sessions"]
    assert any(s["id"] == sid for s in sessions)


def test_unknown_ids_return_404(client):
    assert client.get("/api/tracks/nope").status_code == 404
    assert client.get("/api/exhibits/nope").status_code == 404
    assert client.post(
        "/api/progress/reports",
        json={"session_id": "x", "track_id": "nope", "start_ms": 0, "end_ms": 1},
    ).status_code == 404
