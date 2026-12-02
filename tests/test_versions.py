"""剪辑表换录 / 版号语义测试。

每个用例用独立的临时 SQLite（通过 DB_PATH 环境变量切换，见 ``vclient`` 夹具），
因此发布产生的版本历史不会影响其它测试模块，版本从 1 开始确定可算。
"""

import sqlite3
import uuid

import pytest

from app.db import INITIAL_VERSION, init_db
from app.seed import initialize_database

ZH = "tr-bianzhong-zh"
EN = "tr-bianzhong-en"


@pytest.fixture()
def vclient(client, monkeypatch, tmp_path):
    """把服务指向一个全新的临时库，并重新初始化（含 demo 种子）。"""
    db_file = tmp_path / "versions.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    initialize_database()
    yield client


def _current(client, track=ZH) -> int:
    r = client.get(f"/api/tracks/{track}/versions")
    assert r.status_code == 200
    return r.json()["current_version"]


def _report(client, sid, track, intervals, version=None, **extra):
    body = {"session_id": sid, "track_id": track, **extra}
    if intervals is not None:
        body["intervals"] = [
            {"start_ms": s, "end_ms": e} for s, e in intervals
        ]
    if version is not None:
        body["version"] = version
    return client.post("/api/progress/reports", json=body)


def _publish(client, track=ZH, *, expected, replacements, **extra):
    return client.post(
        f"/api/tracks/{track}/publish",
        json={"expected_version": expected, "replacements": replacements, **extra},
    )


def _sid(prefix="v"):
    return f"pytest-{prefix}-" + uuid.uuid4().hex[:8]


def test_catalog_makeup_and_progress_expose_version(vclient):
    catalog = vclient.get("/api/catalog").json()
    for track in catalog["exhibits"][0]["tracks"]:
        assert track["version"] == INITIAL_VERSION

    makeup = vclient.get(
        "/api/makeup-list", params={"session_id": "demo", "track_id": ZH}
    ).json()
    assert makeup["version"] == INITIAL_VERSION
    # 未指定版号 -> 现行版（初版），原有答案保持不变。
    assert makeup["shortest_duration"]["segment_nos"] == [4, 6]
    assert makeup["min_blocks"]["segment_nos"] == [4, 5, 6]

    state = vclient.get(f"/api/progress/demo/tracks/{ZH}").json()
    assert state["version"] == INITIAL_VERSION


def test_publish_carries_kept_segment_progress_and_keeps_old_version(vclient):
    sid = _sid()
    assert _current(vclient) == 1

    # 初版：听完第 1、2 段。
    r = _report(vclient, sid, ZH, [(0, 26_000)], version=1)
    assert r.status_code == 201, r.text
    assert r.json()["progress"]["heard_segment_nos"] == [1, 2]

    # 换录第 7 段（12s -> 6s，要点不变）；其余段沿用。
    pub = _publish(
        vclient,
        expected=1,
        replacements=[
            {"segment_no": 7, "duration_ms": 6_000, "point_nos": [2]},
        ],
    )
    assert pub.status_code == 201, pub.text
    body = pub.json()
    assert body["previous_version"] == 1
    assert body["current_version"] == 2
    assert body["replaced_segment_nos"] == [7]
    assert body["kept_segment_nos"] == [1, 2, 3, 4, 5, 6, 8]
    assert body["total_duration_ms"] == 98_000
    assert body["segments"][6]["duration_ms"] == 6_000

    # 新版按新时间轴计算：沿用的 1、2 段整段听过被搬移过来。
    v2 = vclient.get(
        "/api/progress/" + sid + "/tracks/" + ZH,
        params={"version": 2},
    ).json()
    assert v2["version"] == 2
    assert v2["heard_segment_nos"] == [1, 2]
    assert v2["track"]["total_duration_ms"] == 98_000
    # 第 8 段起点从 86000 前移到 80000（第 7 段缩短 6s）。
    assert v2["track"]["segments"][7]["start_ms"] == 80_000

    makeup = vclient.get(
        "/api/makeup-list", params={"session_id": sid, "track_id": ZH}
    ).json()
    assert makeup["version"] == 2
    assert makeup["heard_segment_nos"] == [1, 2]
    # 旧版原样保留（旧区间还在，仍按初版音段解释）。
    v1 = vclient.get(
        "/api/progress/" + sid + "/tracks/" + ZH, params={"version": 1}
    ).json()
    assert v1["version"] == 1
    assert v1["heard_segment_nos"] == [1, 2]
    assert v1["stored_interval_counts"] == {"1": 1, "2": 2}


def test_replaced_segment_resets_even_with_identical_duration_and_points(vclient):
    sid = _sid()
    # 初版听完第 3 段（[26000,32000)，6s，要点 3）。
    # 整段听完第 3 段需要覆盖 [26000,32000)；[26000,32000) 只有 6000ms。
    r = _report(vclient, sid, ZH, [(26_000, 32_000)], version=1)
    assert r.status_code == 201
    assert r.json()["progress"]["heard_segment_nos"] == [3]

    pub = _publish(
        vclient,
        expected=1,
        replacements=[{"segment_no": 3, "duration_ms": 6_000, "point_nos": [3]}],
    )
    assert pub.status_code == 201
    assert pub.json()["replaced_segment_nos"] == [3]
    assert pub.json()["carried_intervals"] >= 0

    v2 = vclient.get(
        "/api/progress/" + sid + "/tracks/" + ZH, params={"version": 2}
    ).json()
    assert v2["heard_segment_nos"] == []  # 换录段从零计
    assert v2["unheard_point_nos"] == [1, 2, 3, 4, 5, 6]
    # 同为 6s 的“相同内容换录”也不搬移：旧版第 3 段仍算听过。
    v1 = vclient.get(
        "/api/progress/" + sid + "/tracks/" + ZH, params={"version": 1}
    ).json()
    assert v1["heard_segment_nos"] == [3]

    # 新版从零重听整段即算听过。
    r = _report(vclient, sid, ZH, [(26_000, 32_000)], version=2)
    assert r.status_code == 201
    assert r.json()["progress"]["heard_segment_nos"] == [3]


def test_old_version_report_accepted_and_validated_against_old_timeline(vclient):
    sid = _sid()
    pub = _publish(
        vclient,
        expected=1,
        replacements=[{"segment_no": 8, "duration_ms": 8_000, "point_nos": [6]}],
    )
    assert pub.status_code == 201
    new_total = pub.json()["total_duration_ms"]
    assert new_total == 94_000
    assert _current(vclient) == 2

    # 旧设备仍在放初版：按初版 104000ms 校验，[0,104000) 合法。
    r = _report(vclient, sid, ZH, [(0, 104_000)], version=1)
    assert r.status_code == 201, r.text
    assert r.json()["progress"]["version"] == 1
    assert r.json()["progress"]["heard_segment_nos"] == [1, 2, 3, 4, 5, 6, 7, 8]

    # 同一区间如果标成现行版 2，则越界（新版总长 94000）-> 整批退回。
    bad = _report(vclient, sid, ZH, [(0, 104_000)], version=2)
    assert bad.status_code == 422
    assert bad.json()["detail"]["code"] == "interval_out_of_bounds"
    assert bad.json()["detail"]["version"] == 2
    assert bad.json()["detail"]["accepted_count"] == 0

    # 旧版进度在读取新版时被投影进来（旧机上报发生在换版之前）。
    v2 = vclient.get(
        "/api/progress/" + sid + "/tracks/" + ZH, params={"version": 2}
    ).json()
    assert v2["heard_segment_nos"] == [1, 2, 3, 4, 5, 6, 7]
    assert "1" in v2["stored_interval_counts"]
    # 第 8 段虽被换录（从零计），但旧段整段听过的是旧内容；
    # 新版 8 段起点 94000、时长 8000，旧区间 [86000,104000) 投影后为空。
    assert v2["raw_intervals"][0]["projected_from"] == 1

    # 换版后成功上报的旧版区间也要在新版生效：旧机补报初版第 3 段
    # [26000,32000)，这一部分在新版仍是第 3 段（起点 26000 未变）。
    late_old = _report(vclient, sid, ZH, [(26_000, 32_000)], version=1)
    assert late_old.status_code == 201
    v2_after = vclient.get(
        "/api/progress/" + sid + "/tracks/" + ZH, params={"version": 2}
    ).json()
    assert v2_after["heard_segment_nos"] == [1, 2, 3, 4, 5, 6, 7]
    # 旧版自身进度照旧完整（换录段在旧版仍算听过）。
    v1_after = vclient.get(
        "/api/progress/" + sid + "/tracks/" + ZH, params={"version": 1}
    ).json()
    assert v1_after["heard_segment_nos"] == [1, 2, 3, 4, 5, 6, 7, 8]

    # 不存在的版号整批退回。
    missing = _report(vclient, sid, ZH, [(0, 1_000)], version=99)
    assert missing.status_code == 422
    assert missing.json()["detail"]["code"] == "version_not_found"


def test_unversioned_report_is_interpreted_as_initial_version(vclient):
    sid = _sid()
    pub = _publish(
        vclient,
        expected=1,
        replacements=[{"segment_no": 8, "duration_ms": 8_000, "point_nos": [6]}],
    )
    assert pub.status_code == 201

    # 不带 version 的上报 -> 初版 1（与旧库记录同一解释）。
    r = _report(vclient, sid, ZH, [(0, 10_000)])
    assert r.status_code == 201, r.text
    assert r.json()["version"] == 1
    v1 = vclient.get(
        "/api/progress/" + sid + "/tracks/" + ZH, params={"version": 1}
    ).json()
    assert v1["heard_segment_nos"] == [1]
    v2 = vclient.get(
        "/api/progress/" + sid + "/tracks/" + ZH, params={"version": 2}
    ).json()
    assert v2["heard_segment_nos"] == [1]  # 未带版号 -> 初版，投影进现行版
    assert "1" in v2["stored_interval_counts"]

    # 初版旧时间轴上越界（新版会合法）的区间也应被按初版拒绝。
    stale_bad = _report(vclient, sid, ZH, [(0, 110_000)])
    assert stale_bad.status_code == 422
    assert "end_beyond_track" in stale_bad.json()["detail"]["rejected"][0]["reasons"]


def test_cross_segment_report_on_new_version_timeline(vclient):
    sid = _sid()
    pub = _publish(
        vclient,
        expected=1,
        replacements=[
            {"segment_no": 2, "duration_ms": 8_000, "point_nos": [2, 3]},
            {"segment_no": 4, "duration_ms": 14_000, "point_nos": [4, 5]},
        ],
    )
    assert pub.status_code == 201
    segments = pub.json()["segments"]
    # 新时间轴：1=[0,10000) 2=[10000,18000) 3=[18000,24000) 4=[24000,38000)
    assert [(s["no"], s["start_ms"], s["end_ms"]) for s in segments[:4]] == [
        (1, 0, 10_000),
        (2, 10_000, 18_000),
        (3, 18_000, 24_000),
        (4, 24_000, 38_000),
    ]

    # 单条跨段大区间，按新版时间轴应整段覆盖第 1–4 段。
    r = _report(vclient, sid, ZH, [(0, 38_000)], version=2)
    assert r.status_code == 201, r.text
    assert r.json()["progress"]["heard_segment_nos"] == [1, 2, 3, 4]
    assert r.json()["progress"]["heard_point_nos"] == [1, 2, 3, 4, 5]

    makeup = vclient.get(
        "/api/makeup-list", params={"session_id": sid, "track_id": ZH}
    ).json()
    assert makeup["version"] == 2
    assert makeup["unheard_point_nos"] == [6]

    # 同一条区间若按初版时间轴解释，只覆盖到初版第 4 段的前 6000ms，不算整段。
    r1 = _report(vclient, sid, ZH, [(0, 38_000)], version=1)
    assert r1.status_code == 201
    assert r1.json()["progress"]["heard_segment_nos"] == [1, 2, 3]


def test_stale_publish_is_rejected_atomically(vclient):
    # demo 会话有种子进度，用于断言“退回后现行版进度不变”。
    pub = _publish(
        vclient, expected=1,
        replacements=[{"segment_no": 7, "duration_ms": 12_000, "point_nos": [2]}],
    )
    assert pub.status_code == 201
    before_versions = vclient.get(f"/api/tracks/{ZH}/versions").json()
    before_state = vclient.get(
        "/api/progress/demo/tracks/" + ZH
    ).json()

    # 拿旧版号 1 再发布（请求已过期）。
    stale = _publish(
        vclient, expected=1,
        replacements=[{"segment_no": 3, "duration_ms": 1_000, "point_nos": [3]}],
    )
    assert stale.status_code == 409
    detail = stale.json()["detail"]
    assert detail["code"] == "publish_version_stale"
    assert detail["expected_version"] == 1
    assert detail["current_version"] == 2

    after_versions = vclient.get(f"/api/tracks/{ZH}/versions").json()
    after_state = vclient.get("/api/progress/demo/tracks/" + ZH).json()
    assert after_versions == before_versions
    assert after_state == before_state
    # 继续按现行版计算。
    makeup = vclient.get(
        "/api/makeup-list", params={"session_id": "demo", "track_id": ZH}
    ).json()
    assert makeup["version"] == 2

    # 当前版号发布可以成功。
    ok = _publish(
        vclient, expected=2,
        replacements=[{"segment_no": 3, "duration_ms": 1_000, "point_nos": [3]}],
    )
    assert ok.status_code == 201
    assert ok.json()["current_version"] == 3


@pytest.mark.parametrize(
    "replacements, expected_code",
    [
        ([{"segment_no": 99, "duration_ms": 5_000, "point_nos": [1]}],
         "invalid_publish_content"),
        ([{"segment_no": 2, "duration_ms": 5_000, "point_nos": [9]}],
         "invalid_publish_content"),
        ([{"segment_no": 2, "duration_ms": 5_000, "point_nos": []}],
         None),  # Pydantic 形状校验：detail 为列表
        ([{"segment_no": 2, "duration_ms": 5_000, "point_nos": [2]},
          {"segment_no": 2, "duration_ms": 6_000, "point_nos": [2]}],
         "invalid_publish_content"),
    ],
)
def test_invalid_publish_is_rejected_atomically(vclient, replacements, expected_code):
    before = vclient.get(f"/api/tracks/{ZH}/versions").json()
    before_state = vclient.get("/api/progress/demo/tracks/" + ZH).json()

    r = _publish(vclient, expected=1, replacements=replacements)
    assert r.status_code == 422, r.text
    if expected_code is not None:
        assert r.json()["detail"]["code"] == expected_code
        assert r.json()["detail"]["current_version"] == 1

    after = vclient.get(f"/api/tracks/{ZH}/versions").json()
    after_state = vclient.get("/api/progress/demo/tracks/" + ZH).json()
    assert after == before
    assert after_state == before_state
    assert vclient.get(
        "/api/makeup-list", params={"session_id": "demo", "track_id": ZH}
    ).json()["version"] == 1


def test_publish_shape_errors_return_422(vclient):
    # 非正时长由 Pydantic 拦截（同样整次退回，不会新建版本）。
    r = _publish(vclient, expected=1,
                 replacements=[{"segment_no": 2, "duration_ms": 0,
                                "point_nos": [2]}])
    assert r.status_code == 422
    assert vclient.get(f"/api/tracks/{ZH}/versions").json()["current_version"] == 1

    # 缺少 current version。
    r = _publish(vclient, expected=1, replacements=[])
    assert r.status_code == 422
    r = _publish(vclient, expected=1, replacements=None)
    assert r.status_code == 422
    assert vclient.get(f"/api/tracks/{ZH}/versions").json()["current_version"] == 1


def test_versions_and_old_reports_survive_restart(vclient):
    sid = _sid()
    pub = _publish(
        vclient, expected=1,
        replacements=[{"segment_no": 7, "duration_ms": 12_000, "point_nos": [2]}],
    )
    assert pub.status_code == 201
    r = _report(vclient, sid, ZH, [(0, 10_000)], version=1)
    assert r.status_code == 201

    # 模拟重启：重新跑启动初始化（建表 + 种子 + 迁移），版本与上报应原样可查。
    initialize_database()
    versions = vclient.get(f"/api/tracks/{ZH}/versions").json()
    assert [v["version"] for v in versions["versions"]] == [1, 2]
    assert versions["current_version"] == 2
    old = vclient.get(
        "/api/progress/" + sid + "/tracks/" + ZH, params={"version": 1}
    ).json()
    assert old["heard_segment_nos"] == [1]
    cur = vclient.get("/api/progress/" + sid + "/tracks/" + ZH).json()
    assert cur["version"] == 2

    # 重启后仍能接收旧版上报。
    again = _report(vclient, sid, ZH, [(0, 26_000)], version=1)
    assert again.status_code == 201
    assert again.json()["progress"]["heard_segment_nos"] == [1, 2]


def test_legacy_database_migrates_to_initial_version(tmp_path):
    """旧库（无 version 列）升级后，历史上报全部按初版 1 解释。"""
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_file)
    conn.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            label TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '2026-01-01T00:00:00.000Z'
        );
        CREATE TABLE play_intervals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            track_id TEXT NOT NULL,
            start_ms INTEGER NOT NULL,
            end_ms INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT '2026-01-01T00:00:00.000Z'
        );
        INSERT INTO sessions (id, label) VALUES ('old-device', '旧机');
        INSERT INTO play_intervals (session_id, track_id, start_ms, end_ms)
        VALUES ('old-device', 'tr-bianzhong-zh', 0, 26000);
        """
    )
    conn.commit()
    conn.close()

    init_db(str(db_file))

    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(play_intervals)")}
    assert "version" in cols
    rows = conn.execute(
        "SELECT version, start_ms, end_ms FROM play_intervals ORDER BY id"
    ).fetchall()
    assert [(r["version"], r["start_ms"], r["end_ms"]) for r in rows] == [
        (1, 0, 26_000)
    ]
    # 版本表已建好，初版仍是现行版。
    version_rows = conn.execute(
        "SELECT track_id, version FROM track_versions"
    ).fetchall()
    assert version_rows == []
    conn.close()
