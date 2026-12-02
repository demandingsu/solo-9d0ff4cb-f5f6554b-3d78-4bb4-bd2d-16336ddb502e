"""首次启动时初始化 SQLite 并写入 /docs 试用的样例会话进度。

样例会话 ``demo`` 在中文轨上预置 3 条**乱序且重叠**的上报：

- [0,10000)            -> 第1段完整 -> 要点 1 已听
- [18000,26000) 与
- [10000,20000) 重叠   -> 并集 [10000,26000) = 第2段 -> 要点 2,3 已听

于是中文轨已听要点 {1,2,3}，未听 {4,5,6}，两种补听单分别为：

- 总时长最短：第 4、6 段 [4,6]，34000ms，2 块；
- 块数最少：第 4、5、6 段 [4,5,6]，42000ms，1 块
  （第5段本身只重复要点5，但作为相邻衔接把两块连成一块）。

英文轨刻意不留任何进度：在同一会话切到英文轨会得到整轨覆盖单，
正好用于演示「换语言」。第4段的补全则留给演示页按钮或自测脚本的
「迟到的上报」场景。
"""

from __future__ import annotations

import sqlite3

from .catalog import SAMPLE_EXHIBIT
from .db import ensure_session, init_db, list_intervals

DEMO_SESSION_ID = "demo"
DEMO_LABEL = "样例会话（/docs 与演示页试用）"

# (track_id, [(start_ms, end_ms), ...]) —— 故意乱序排列，含重叠。
DEMO_SEED_INTERVALS: dict[str, list[tuple[int, int]]] = {
    "tr-bianzhong-zh": [
        (18_000, 26_000),  # 第2段尾部，先于头部上报
        (0, 10_000),       # 第1段完整
        (10_000, 20_000),  # 第2段头部，与上一条重叠 [18k,20k)
    ],
    # 英文轨刻意留空：换轨后应得到整轨补听单，便于试「换语言」。
}


def seed_demo(conn: sqlite3.Connection) -> bool:
    """幂等写入样例进度；返回本次是否新写入。"""
    ensure_session(conn, DEMO_SESSION_ID, DEMO_LABEL)
    inserted_any = False
    for track_id, intervals in DEMO_SEED_INTERVALS.items():
        existing = list_intervals(conn, DEMO_SESSION_ID, track_id)
        if existing:
            continue
        for start_ms, end_ms in intervals:
            conn.execute(
                "INSERT INTO play_intervals (session_id, track_id, start_ms, end_ms) "
                "VALUES (?, ?, ?, ?)",
                (DEMO_SESSION_ID, track_id, start_ms, end_ms),
            )
            inserted_any = True
    conn.commit()
    return inserted_any


def initialize_database(path: str | None = None) -> None:
    init_db(path)
    from .db import connect

    conn = connect(path)
    try:
        seed_demo(conn)
    finally:
        conn.close()


def catalog_summary() -> dict:
    return {
        "exhibit_id": SAMPLE_EXHIBIT.id,
        "track_ids": [t.id for t in SAMPLE_EXHIBIT.tracks],
    }
