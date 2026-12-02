"""剪辑表（音轨版本）的读取、校验、发布与「旧版晚到上报」的投影。

语义（与题面对齐）
------------------
- 一条音轨有多个**剪辑表版本**：版本 1 是代码内的样例目录（初版），
  之后的版本由发布接口写入数据库。版号从 1 连续递增，旧版本永久保留。
- **发布请求**携带：音轨 ID、当前版号（乐观锁）、替换段号、替换段的新时长
  与要点。服务端校验通过后发布新版；校验失败（版号过期 / 内容无效 / 段号
  非法）时**整次发布退回**，现行版号与现行剪辑表都不变，进度继续按现行版
  计算。发布在单个事务中完成：先搬移沿用段进度、写版本行，任一步失败全部
  回滚。
- **沿用的音段**：段号、时长、要点不变；把旧版中该段**已播的部分**按
  「段内相对位置」搬到新版对应段。因为音段在轨内首尾相接，只有被替换段
  的时长会改变时间轴，所以搬移是「段首对齐 + 段内偏移不变」，新版段起点
  变化由 ``new_seg.start_ms - old_seg.start_ms`` 体现。
- **换录段**：即使新时长和要点与旧版完全相同，也**从零计**，不搬运任何
  上报。
- 上报按设备播放的版号校验；缺省版号解释为初版 1。进度查询与补听单可指定
  版号，缺省按现行版。
- 换版前后成功上报的区间都计入：
  * 换版时已在库中的旧版进度，按上面的规则搬到新版；
  * 换版后才到的旧版上报，在**读取该会话的新版进度时**投影到新版：
    逐版向后走，遇到该版换录的段就丢弃，其余段的段内偏移原样保留。
    旧版上报本身始终留在旧版（旧版进度查询照旧完整）。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from .catalog import MAX_SEGMENTS_PER_TRACK, Exhibit, Segment, Track
from .db import (
    INITIAL_VERSION,
    current_version,
    insert_version,
    list_intervals,
    list_version_rows,
    next_version,
    version_row,
)
from .progress import merge_intervals


@dataclass(frozen=True)
class TrackVersion:
    version: int
    segments: tuple[Segment, ...]
    created_at: str = ""
    source: str = "initial"  # initial | published
    replaced_segment_nos: tuple[int, ...] = field(default_factory=tuple)

    @property
    def total_ms(self) -> int:
        return sum(seg.duration_ms for seg in self.segments)

    def as_track(self, base: Track) -> Track:
        """以静态目录的 Track 为壳（ID/语言/标签），换成该版的音段。"""
        return Track(
            id=base.id,
            exhibit_id=base.exhibit_id,
            language=base.language,
            label=base.label,
            segments=self.segments,
            version=self.version,
        )

    def as_dict(self, base: Track) -> dict:
        return {
            "track_id": base.id,
            "version": self.version,
            "source": self.source,
            "created_at": self.created_at,
            "replaced_segment_nos": list(self.replaced_segment_nos),
            "segment_count": len(self.segments),
            "total_duration_ms": self.total_ms,
            "segments": [seg.as_dict() for seg in self.segments],
        }


def build_segments(raw: list[tuple[int, tuple[int, ...]]]) -> tuple[Segment, ...]:
    """从 ``(duration_ms, point_nos)`` 构造首尾相接的音段（同 catalog 规则）。"""
    segments: list[Segment] = []
    cursor = 0
    for index, (duration_ms, point_nos) in enumerate(raw, start=1):
        start = cursor
        end = cursor + duration_ms
        segments.append(
            Segment(
                no=index,
                duration_ms=duration_ms,
                point_nos=tuple(point_nos),
                start_ms=start,
                end_ms=end,
            )
        )
        cursor = end
    return tuple(segments)


def _segments_from_json(text: str) -> tuple[Segment, ...]:
    data = json.loads(text)
    raw = [
        (int(item["duration_ms"]), tuple(int(p) for p in item["point_nos"]))
        for item in data
    ]
    return build_segments(raw)


def _segments_to_json(segments: tuple[Segment, ...]) -> str:
    return json.dumps(
        [
            {
                "no": seg.no,
                "duration_ms": seg.duration_ms,
                "point_nos": list(seg.point_nos),
            }
            for seg in segments
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _replaced_from_row(row: dict[str, Any]) -> tuple[int, ...]:
    raw = row.get("replaced_json") or "[]"
    return tuple(int(n) for n in json.loads(raw))


def _version_from_row(row: dict[str, Any]) -> TrackVersion:
    return TrackVersion(
        version=int(row["version"]),
        segments=_segments_from_json(str(row["segments_json"])),
        created_at=str(row["created_at"]),
        source="published",
        replaced_segment_nos=_replaced_from_row(row),
    )


def _initial_version(base: Track) -> TrackVersion:
    return TrackVersion(
        version=INITIAL_VERSION, segments=base.segments, source="initial"
    )


def list_versions(conn: sqlite3.Connection, base: Track) -> list[TrackVersion]:
    """该轨全部版本（升序）：初版 1 + 全部已发布版本。"""
    versions = [_initial_version(base)]
    versions.extend(_version_from_row(row) for row in list_version_rows(conn, base.id))
    return versions


def get_version(
    conn: sqlite3.Connection, base: Track, version: int | None
) -> TrackVersion | None:
    """取某版；``version=None`` 表示现行版。不存在返回 None。"""
    resolved = current_version(conn, base.id) if version is None else version
    if resolved == INITIAL_VERSION:
        return _initial_version(base)
    row = version_row(conn, base.id, resolved)
    if row is None:
        return None
    return _version_from_row(row)


def resolve_track(
    conn: sqlite3.Connection, base: Track, version: int | None
) -> Track | None:
    tv = get_version(conn, base, version)
    return None if tv is None else tv.as_track(base)


def exhibit_as_dict(
    conn: sqlite3.Connection, exhibit: Exhibit, *, with_segments: bool = True
) -> dict:
    """目录响应：轨道用**现行版**音段，并标出 ``version``。"""
    return {
        "id": exhibit.id,
        "name": exhibit.name,
        "summary": exhibit.summary,
        "points": [
            {"no": p.no, "title": p.title, "title_en": p.title_en}
            for p in exhibit.points
        ],
        "tracks": [
            track.as_dict(with_segments=with_segments)
            for track in (resolve_track(conn, t, None) for t in exhibit.tracks)
            if track is not None
        ],
    }


# ---------------------------------------------------------------------------
# 换版时的进度搬移
# ---------------------------------------------------------------------------

def _translate_kept_progress(
    old_segments: tuple[Segment, ...],
    new_segments: tuple[Segment, ...],
    kept_nos: list[int],
    old_pairs: list[tuple[int, int]],
) -> list[tuple[int, int]]:
    """把旧版沿用段里已播的毫秒区间平移到新版对应段的时间轴。

    - 先合并旧版区间（乱序/重叠/相接都归一）；
    - 只取落在沿用段 ``[old.start, old.end)`` 内的部分；
    - 段内相对偏移不变，段首换到新段起点（沿用段时长不变，故终点也不越界）；
    - 换录段不处理，因此它们在新版天然从零计。
    """
    merged = merge_intervals(old_pairs)
    translated: list[tuple[int, int]] = []
    for seg_no in kept_nos:
        old_seg = old_segments[seg_no - 1]
        new_seg = new_segments[seg_no - 1]
        delta = new_seg.start_ms - old_seg.start_ms
        for start, end in merged:
            left = max(start, old_seg.start_ms)
            right = min(end, old_seg.end_ms)
            if right <= left:
                continue
            new_start = left + delta
            new_end = min(right + delta, new_seg.end_ms)
            if new_end > new_start:
                translated.append((new_start, new_end))
    return translated


def _sessions_with_progress(
    conn: sqlite3.Connection, track_id: str, version: int
) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT session_id FROM play_intervals "
        "WHERE track_id = ? AND version = ? ORDER BY session_id ASC",
        (track_id, version),
    ).fetchall()
    return [str(r["session_id"]) for r in rows]


# ---------------------------------------------------------------------------
# 旧版晚到上报 -> 新版投影
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 发布
# ---------------------------------------------------------------------------

class PublishValidationError(ValueError):
    """发布内容无效；``details`` 用于 HTTP 错误体。"""

    def __init__(self, code: str, details: list[dict] | None = None):
        super().__init__(code)
        self.code = code
        self.details = details or []


def validate_replacements(
    exhibit: Exhibit,
    old_segments: tuple[Segment, ...],
    replacements: dict[int, tuple[int, tuple[int, ...]]],
) -> None:
    """校验替换段号、时长与要点；任何无效项都让整次发布退回。"""
    if not replacements:
        raise PublishValidationError(
            "no_segments_replaced", [{"reason": "至少需要替换一个音段"}]
        )
    point_nos = {p.no for p in exhibit.points}
    details: list[dict] = []
    for seg_no, (duration_ms, points) in replacements.items():
        reasons: list[str] = []
        if not (1 <= seg_no <= len(old_segments)):
            reasons.append("segment_no_unknown")
        if isinstance(duration_ms, bool) or not isinstance(duration_ms, int):
            reasons.append("duration_not_int")
        elif duration_ms <= 0:
            reasons.append("duration_not_positive")
        if not points:
            reasons.append("point_nos_empty")
        unknown = set(points) - point_nos
        if unknown:
            reasons.append("point_nos_unknown")
        if reasons:
            details.append(
                {
                    "segment_no": seg_no,
                    "duration_ms": duration_ms,
                    "point_nos": list(points),
                    "reasons": reasons,
                }
            )
    if details:
        raise PublishValidationError("invalid_publish_content", details)


def publish_version(
    conn: sqlite3.Connection,
    base: Track,
    *,
    expected_version: int,
    replacements: dict[int, tuple[int, tuple[int, ...]]],
    exhibit: Exhibit,
) -> tuple[TrackVersion, dict[str, Any]]:
    """发布新版剪辑表并搬移沿用段的已播部分；调用方已完成校验。

    ``replacements[no] = (duration_ms, point_nos)``；未给出的段沿用旧版。
    返回 ``(新版 TrackVersion, 搬移汇总)``。所有写操作在同一事务里，
    异常由路由层回滚。
    """
    del exhibit  # 校验已在路由层完成
    old_tv = get_version(conn, base, expected_version)
    if old_tv is None:
        raise PublishValidationError(
            "current_version_not_found",
            [{"current_version": expected_version, "reason": "版号不存在"}],
        )

    raw: list[tuple[int, tuple[int, ...]]] = []
    for seg in old_tv.segments:
        raw.append(
            replacements.get(seg.no, (seg.duration_ms, tuple(seg.point_nos)))
        )
    new_segments = build_segments(raw)
    if not 1 <= len(new_segments) <= MAX_SEGMENTS_PER_TRACK:
        raise PublishValidationError(
            "invalid_publish_content",
            [{"reason": f"段数必须在 1..{MAX_SEGMENTS_PER_TRACK} 之间"}],
        )

    kept_nos = [seg.no for seg in old_tv.segments if seg.no not in replacements]
    replaced_nos = sorted(replacements)
    new_version = expected_version + 1

    carry_sessions: list[dict[str, Any]] = []
    total_carried = 0
    for session_id in _sessions_with_progress(conn, base.id, expected_version):
        rows = list_intervals(conn, session_id, base.id, version=expected_version)
        old_pairs = [(int(r["start_ms"]), int(r["end_ms"])) for r in rows]
        translated = _translate_kept_progress(
            old_tv.segments, new_segments, kept_nos, old_pairs
        )
        for start_ms, end_ms in translated:
            conn.execute(
                "INSERT INTO play_intervals "
                "(session_id, track_id, version, start_ms, end_ms) "
                "VALUES (?, ?, ?, ?, ?)",
                (session_id, base.id, new_version, start_ms, end_ms),
            )
        total_carried += len(translated)
        carry_sessions.append(
            {
                "session_id": session_id,
                "old_intervals": len(old_pairs),
                "carried_intervals": len(translated),
                "kept_segment_nos": kept_nos,
            }
        )

    insert_version(
        conn,
        base.id,
        new_version,
        _segments_to_json(new_segments),
        json.dumps(replaced_nos),
    )
    new_tv = TrackVersion(
        version=new_version,
        segments=new_segments,
        source="published",
        replaced_segment_nos=tuple(replaced_nos),
    )
    summary = {
        "replaced_segment_nos": replaced_nos,
        "kept_segment_nos": kept_nos,
        "old_version": expected_version,
        "new_version": new_version,
        "carried_intervals": total_carried,
        "sessions": carry_sessions,
    }
    return new_tv, summary


def effective_intervals(
    conn: sqlite3.Connection,
    base: Track,
    session_id: str,
    version: int,
) -> tuple[list[dict[str, Any]], dict[int, int]]:
    """某会话在某版上应计入的全部原始上报（含更早版本晚到的上报）。

    - 本版自己的上报：原样返回（``id`` 等字段保留）；
    - 更早版本的上报：逐版向后投影到本版，合成
      ``id=None / projected_from=<原始来源版>`` 的行；
    - 本版之后（更新）的上报不向旧版回流——旧版只按旧版自己的记录计算。

    返回 ``(rows, source_counts)``；后者是实际计入的来源版号及条数。
    """
    own: list[dict[str, Any]] = [
        dict(row) for row in list_intervals(conn, session_id, base.id, version=version)
    ]
    counts: dict[int, int] = {version: len(own)} if own else {}
    if version <= INITIAL_VERSION:
        return own, counts

    # 逐版向后：每一跳只保留目标版「沿用段」的进度。
    # 中间版 = 从更早版本投影来的 + 该版自己的上报（含发布时搬入的行），
    # 两者合并后再交给下一跳。
    old_segments = _initial_version(base).segments
    initial_rows = list_intervals(
        conn, session_id, base.id, version=INITIAL_VERSION
    )
    current = merge_intervals(
        [(int(r["start_ms"]), int(r["end_ms"])) for r in initial_rows]
    )
    if initial_rows:
        counts[INITIAL_VERSION] = len(initial_rows)
    walk = INITIAL_VERSION
    while walk < version:
        nxt = next_version(conn, base.id, walk)
        if nxt is None or nxt > version:
            break  # 目标版不在已发布链条上（前置校验已拦住）
        new_tv = get_version(conn, base, nxt)
        assert new_tv is not None
        kept_nos = [
            seg.no
            for seg in old_segments
            if seg.no not in set(new_tv.replaced_segment_nos)
        ]
        current = _translate_kept_progress(
            old_segments, new_tv.segments, kept_nos, current
        )
        if nxt < version:
            mid = list_intervals(conn, session_id, base.id, version=nxt)
            if mid:
                counts[nxt] = len(mid)
                current = merge_intervals(
                    current
                    + [(int(r["start_ms"]), int(r["end_ms"])) for r in mid]
                )
            old_segments = new_tv.segments
            walk = nxt
            continue

        # 到达目标版：晚到的旧版进度并进本版记录。
        # 发布时已把当时库中的旧版进度搬进本版，因此投影结果可能与
        # 本版已有行完全重合（同样的 [start,end)），这类行不再重复列出。
        existing_spans = {(r["start_ms"], r["end_ms"]) for r in own}
        for start_ms, end_ms in current:
            if (start_ms, end_ms) in existing_spans:
                continue
            own.append(
                {
                    "id": None,
                    "version": version,
                    "projected_from": INITIAL_VERSION,
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "created_at": "",
                }
            )
            existing_spans.add((start_ms, end_ms))
        walk = nxt
    return own, counts
