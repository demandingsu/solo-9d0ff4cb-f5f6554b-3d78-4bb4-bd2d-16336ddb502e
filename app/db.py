"""SQLite 持久层：按会话 + 音轨 + 剪辑表版号记录已播毫秒区间。

设计要点：
- 目录初版（版号 1）来自代码里的样例目录；之后的版本由 publish 接口写入。
- 每次发布是一个原子事务：追加新版本行；版本号连续递增、不覆盖旧版本。
- 上报只追加、不去重、不覆盖；乱序与重叠由读取时合并处理。
- 旧库里的 ``play_intervals`` 没有 ``version`` 列，启动时一次性回填为 1；
  未带版号的上报在路由层解释为初版（1）。
- 越界区间在路由层校验，拒绝时不写任何数据（批量整批事务）。
- 每个请求开一个连接；开启 WAL 与外键。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .config import db_path

INITIAL_VERSION = 1
MAX_SEGMENTS_PER_TRACK = 16

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    id         TEXT PRIMARY KEY,
    label      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS play_intervals (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    track_id   TEXT NOT NULL,
    version    INTEGER NOT NULL DEFAULT 1,
    start_ms   INTEGER NOT NULL,
    end_ms     INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_play_intervals_versioned
    ON play_intervals(session_id, track_id, version, id);

-- 某条音轨的剪辑表版本历史：每个 (track_id, version) 一行，
-- segments_json 保存该版的段时长与要点；replaced_json 记录该版发布时
-- 被换录（从零计）的段号，用于把旧版晚到的上报投影到新版。
-- version=1 是代码内初版，不落库。
CREATE TABLE IF NOT EXISTS track_versions (
    track_id      TEXT NOT NULL,
    version       INTEGER NOT NULL,
    segments_json TEXT NOT NULL,
    replaced_json TEXT NOT NULL DEFAULT '[]',
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (track_id, version)
);
"""


def connect(path: str | None = None) -> sqlite3.Connection:
    path = path or db_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _migrate_legacy_schema(conn: sqlite3.Connection) -> None:
    """把旧库升级到带版号的表结构；对已有数据安全、幂等。

    旧库的 ``play_intervals`` 只有 ``(session, track, start, end)``：这些上报
    发生在换录之前，按题面解释为**初版**进度。补列时 DEFAULT 1 正好完成回填。
    """
    intervals_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='play_intervals'"
    ).fetchone()
    if intervals_table:
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(play_intervals)")
        }
        if "version" not in columns:
            # SQLite 支持 ADD COLUMN 带非空常量默认值；旧行会读到 1。
            conn.execute(
                "ALTER TABLE play_intervals "
                "ADD COLUMN version INTEGER NOT NULL DEFAULT 1"
            )

    # 更早的版本表没有 replaced_json（换录段列表），补列并回填空列表。
    version_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='track_versions'"
    ).fetchone()
    if version_table:
        version_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(track_versions)")
        }
        if "replaced_json" not in version_cols:
            conn.execute(
                "ALTER TABLE track_versions ADD COLUMN replaced_json "
                "TEXT NOT NULL DEFAULT '[]'"
            )


def init_db(path: str | None = None) -> None:
    conn = connect(path)
    try:
        _migrate_legacy_schema(conn)
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()


@contextmanager
def db_session(path: str | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_db() -> Iterator[sqlite3.Connection]:
    """FastAPI 依赖：请求级连接，正常结束提交，异常回滚。"""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_session(
    conn: sqlite3.Connection, session_id: str, label: str | None = None
) -> None:
    """会话不存在则创建；已存在时可选更新 label。"""
    conn.execute(
        "INSERT INTO sessions (id, label) VALUES (?, ?) "
        "ON CONFLICT(id) DO UPDATE SET label = CASE "
        "WHEN excluded.label <> '' THEN excluded.label ELSE sessions.label END",
        (session_id, label or ""),
    )


def create_session(conn: sqlite3.Connection, session_id: str, label: str = "") -> dict[str, Any]:
    ensure_session(conn, session_id, label)
    row = conn.execute(
        "SELECT id, label, created_at FROM sessions WHERE id = ?", (session_id,)
    ).fetchone()
    return dict(row)


def list_sessions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT s.id AS id, s.label AS label, s.created_at AS created_at,
               COUNT(pi.id) AS interval_count,
               COUNT(DISTINCT pi.track_id) AS track_count
        FROM sessions s
        LEFT JOIN play_intervals pi ON pi.session_id = s.id
        GROUP BY s.id
        ORDER BY s.created_at ASC, s.id ASC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def insert_interval(
    conn: sqlite3.Connection,
    session_id: str,
    track_id: str,
    start_ms: int,
    end_ms: int,
    *,
    version: int = INITIAL_VERSION,
) -> int:
    cur = conn.execute(
        "INSERT INTO play_intervals (session_id, track_id, version, start_ms, end_ms) "
        "VALUES (?, ?, ?, ?, ?)",
        (session_id, track_id, version, start_ms, end_ms),
    )
    return int(cur.lastrowid)


def insert_intervals(
    conn: sqlite3.Connection,
    session_id: str,
    track_id: str,
    intervals: list[tuple[int, int]],
    *,
    version: int = INITIAL_VERSION,
) -> list[int]:
    ids: list[int] = []
    for start_ms, end_ms in intervals:
        ids.append(
            insert_interval(
                conn, session_id, track_id, start_ms, end_ms, version=version
            )
        )
    return ids


def list_intervals(
    conn: sqlite3.Connection,
    session_id: str,
    track_id: str,
    *,
    version: int = INITIAL_VERSION,
) -> list[dict[str, Any]]:
    """某会话在某轨**指定版号**上的原始上报（不含其它版号）。"""
    rows = conn.execute(
        "SELECT id, session_id, track_id, version, start_ms, end_ms, created_at "
        "FROM play_intervals "
        "WHERE session_id = ? AND track_id = ? AND version = ? ORDER BY id ASC",
        (session_id, track_id, version),
    ).fetchall()
    return [dict(r) for r in rows]


def raw_interval_pairs(
    conn: sqlite3.Connection,
    session_id: str,
    track_id: str,
    *,
    version: int = INITIAL_VERSION,
) -> list[tuple[int, int]]:
    rows = conn.execute(
        "SELECT start_ms, end_ms FROM play_intervals "
        "WHERE session_id = ? AND track_id = ? AND version = ? ORDER BY id ASC",
        (session_id, track_id, version),
    ).fetchall()
    return [(int(r["start_ms"]), int(r["end_ms"])) for r in rows]


def interval_counts_by_version(
    conn: sqlite3.Connection, session_id: str, track_id: str
) -> dict[int, int]:
    """该会话在该轨各版号上的上报条数（用于提示「另有一版的上报」）。"""
    rows = conn.execute(
        "SELECT version, COUNT(*) AS n FROM play_intervals "
        "WHERE session_id = ? AND track_id = ? GROUP BY version ORDER BY version ASC",
        (session_id, track_id),
    ).fetchall()
    return {int(r["version"]): int(r["n"]) for r in rows}


def delete_track_intervals(
    conn: sqlite3.Connection, session_id: str, track_id: str
) -> int:
    """清空某轨的全部版号进度（换轨重听时一次清干净）。"""
    cur = conn.execute(
        "DELETE FROM play_intervals WHERE session_id = ? AND track_id = ?",
        (session_id, track_id),
    )
    return cur.rowcount


def delete_session_intervals(conn: sqlite3.Connection, session_id: str) -> int:
    cur = conn.execute(
        "DELETE FROM play_intervals WHERE session_id = ?", (session_id,)
    )
    return cur.rowcount


def session_exists(conn: sqlite3.Connection, session_id: str) -> bool:
    row = conn.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone()
    return row is not None


# ---------------------------------------------------------------------------
# 版本历史（发布）
# ---------------------------------------------------------------------------

def current_version(conn: sqlite3.Connection, track_id: str) -> int:
    """库中该轨的现行版号；没有发布记录即初版 1。"""
    row = conn.execute(
        "SELECT MAX(version) AS v FROM track_versions WHERE track_id = ?",
        (track_id,),
    ).fetchone()
    value = row["v"] if row is not None else None
    return int(value) if value is not None else INITIAL_VERSION


def version_row(
    conn: sqlite3.Connection, track_id: str, version: int
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT track_id, version, segments_json, replaced_json, created_at "
        "FROM track_versions WHERE track_id = ? AND version = ?",
        (track_id, version),
    ).fetchone()
    return dict(row) if row is not None else None


def list_version_rows(conn: sqlite3.Connection, track_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT track_id, version, segments_json, replaced_json, created_at "
        "FROM track_versions WHERE track_id = ? ORDER BY version ASC",
        (track_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def insert_version(
    conn: sqlite3.Connection,
    track_id: str,
    version: int,
    segments_json: str,
    replaced_json: str = "[]",
) -> None:
    conn.execute(
        "INSERT INTO track_versions (track_id, version, segments_json, replaced_json) "
        "VALUES (?, ?, ?, ?)",
        (track_id, version, segments_json, replaced_json),
    )


def next_version(conn: sqlite3.Connection, track_id: str, from_version: int) -> int | None:
    """``from_version`` 之后的下一个已发布版号；没有则 None。"""
    row = conn.execute(
        "SELECT MIN(version) AS v FROM track_versions "
        "WHERE track_id = ? AND version > ?",
        (track_id, from_version),
    ).fetchone()
    value = row["v"] if row is not None else None
    return int(value) if value is not None else None


