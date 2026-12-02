"""SQLite 持久层：按会话 + 音轨记录已播毫秒区间（半开 ``[start, end)``）。

设计要点：
- 上报只追加、不去重、不覆盖；乱序与重叠由读取时合并处理。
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
    start_ms   INTEGER NOT NULL,
    end_ms     INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_play_intervals_lookup
    ON play_intervals(session_id, track_id, id);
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


def init_db(path: str | None = None) -> None:
    conn = connect(path)
    try:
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
) -> int:
    cur = conn.execute(
        "INSERT INTO play_intervals (session_id, track_id, start_ms, end_ms) "
        "VALUES (?, ?, ?, ?)",
        (session_id, track_id, start_ms, end_ms),
    )
    return int(cur.lastrowid)


def insert_intervals(
    conn: sqlite3.Connection,
    session_id: str,
    track_id: str,
    intervals: list[tuple[int, int]],
) -> list[int]:
    ids: list[int] = []
    for start_ms, end_ms in intervals:
        ids.append(
            insert_interval(conn, session_id, track_id, start_ms, end_ms)
        )
    return ids


def list_intervals(
    conn: sqlite3.Connection, session_id: str, track_id: str
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, session_id, track_id, start_ms, end_ms, created_at "
        "FROM play_intervals WHERE session_id = ? AND track_id = ? ORDER BY id ASC",
        (session_id, track_id),
    ).fetchall()
    return [dict(r) for r in rows]


def raw_interval_pairs(
    conn: sqlite3.Connection, session_id: str, track_id: str
) -> list[tuple[int, int]]:
    rows = conn.execute(
        "SELECT start_ms, end_ms FROM play_intervals "
        "WHERE session_id = ? AND track_id = ? ORDER BY id ASC",
        (session_id, track_id),
    ).fetchall()
    return [(int(r["start_ms"]), int(r["end_ms"])) for r in rows]


def delete_track_intervals(
    conn: sqlite3.Connection, session_id: str, track_id: str
) -> int:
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
