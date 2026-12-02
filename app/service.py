"""应用服务层：组合 SQLite 进度、覆盖判定与优化器，产出 API 友好的字典。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from .catalog import Track
from .planner import Plan, compute_both_plans
from .progress import (
    heard_point_numbers,
    heard_segment_numbers,
    merge_intervals,
    segment_coverage,
    track_point_numbers,
)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def build_track_state(
    conn: sqlite3.Connection, session_id: str, track: Track
) -> dict:
    """读取某会话在某音轨上的全部上报，计算听取状态。"""
    from .db import list_intervals

    rows = list_intervals(conn, session_id, track.id)
    pairs = [(r["start_ms"], r["end_ms"]) for r in rows]
    merged = merge_intervals(pairs)
    seg_status = segment_coverage(track, pairs)
    heard_nos = [s["no"] for s in seg_status if s["fully_heard"]]
    heard_points = sorted(heard_point_numbers(track, heard_nos))
    all_points = track_point_numbers(track)
    unheard_points = sorted(all_points - set(heard_points))

    return {
        "session_id": session_id,
        "track": track.as_dict(with_segments=True),
        "raw_intervals": [
            {
                "id": r["id"],
                "start_ms": r["start_ms"],
                "end_ms": r["end_ms"],
                "created_at": r["created_at"],
            }
            for r in rows
        ],
        "merged_intervals": [
            {"start_ms": s, "end_ms": e} for s, e in merged
        ],
        "segments": seg_status,
        "heard_segment_nos": heard_nos,
        "heard_point_nos": heard_points,
        "unheard_point_nos": unheard_points,
    }


def _segment_brief(track: Track, no: int) -> dict:
    seg = track.segment(no)
    return seg.as_dict()


def plan_to_dict(track: Track, plan: Plan) -> dict:
    """把 Plan 转成带段详情与块时长的响应体。"""
    seg_by_no = {seg.no: seg for seg in track.segments}
    blocks = []
    for block_no, run in enumerate(plan.runs, start=1):
        blocks.append(
            {
                "block_no": block_no,
                "segment_nos": list(run),
                "duration_ms": sum(seg_by_no[no].duration_ms for no in run),
            }
        )
    return {
        "segment_nos": list(plan.segment_nos),
        "segments": [_segment_brief(track, no) for no in plan.segment_nos],
        "total_duration_ms": plan.total_duration_ms,
        "block_count": plan.block_count,
        "blocks": blocks,
        "covered_point_nos": list(plan.covered_point_nos),
        "empty": len(plan.segment_nos) == 0,
    }


def build_makeup_payload(
    conn: sqlite3.Connection, session_id: str, track: Track
) -> dict:
    """计算某会话在指定音轨上的进度 + 两种补听单。"""
    state = build_track_state(conn, session_id, track)
    unheard = set(state["unheard_point_nos"])
    shortest, min_blocks = compute_both_plans(track, unheard)
    payload = {
        "generated_at": now_iso(),
        "session_id": session_id,
        "exhibit_id": track.exhibit_id,
        "track_id": track.id,
        "language": track.language,
        "heard_segment_nos": state["heard_segment_nos"],
        "heard_point_nos": state["heard_point_nos"],
        "unheard_point_nos": state["unheard_point_nos"],
        "all_heard": not unheard,
        "shortest_duration": plan_to_dict(track, shortest),
        "min_blocks": plan_to_dict(track, min_blocks),
        "selection_policy": (
            "exact enumeration over all subsets of the track's segments; "
            "feasible iff every unheard point is covered; duration objective "
            "minimizes total ms; block objective minimizes consecutive runs "
            "of adjacent selected segment numbers and ties break by shorter "
            "total duration"
        ),
    }
    return payload
