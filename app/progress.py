"""已播区间 -> 音段 / 要点听取状态。

规则（严格按题面）：
- 区间半开 ``[start_ms, end_ms)``，含起点不含终点；
- 允许乱序、重叠、相邻上报；读取时先排序再合并（相接的半开区间可合并）；
- 同一音轨的区间并集**完整覆盖**某音段 ``[seg.start, seg.end)``，
  才算听过该段，进而该段所有要点记为已听；
- 两条音轨各自独立计算，跨轨的半段永远不能拼成一段。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from .catalog import Segment, Track


def merge_intervals(
    intervals: Iterable[tuple[int, int]],
) -> list[tuple[int, int]]:
    """合并重叠或首尾相接的半开区间，返回按起点排序的不相交区间。

    非法的 ``end <= start`` 区间会被丢弃（持久层已拒绝非法上报，
    这里只是防御性处理）。
    """
    valid = sorted((int(s), int(e)) for s, e in intervals if int(e) > int(s))
    merged: list[list[int]] = []
    for start, end in valid:
        if not merged or start > merged[-1][1]:
            # start == 上一段终点时也合并：[a,b) + [b,c) == [a,c)
            merged.append([start, end])
        elif end > merged[-1][1]:
            merged[-1][1] = end
    return [(start, end) for start, end in merged]


def union_covered_length(
    merged: Sequence[tuple[int, int]], lo: int, hi: int
) -> int:
    """返回 ``[lo, hi)`` 被合并区间并集覆盖的毫秒数（0..hi-lo）。"""
    total = 0
    for start, end in merged:
        left = max(start, lo)
        right = min(end, hi)
        if right > left:
            total += right - left
    return min(total, hi - lo)


def is_segment_fully_covered(
    merged: Sequence[tuple[int, int]], segment: Segment
) -> bool:
    """音段的每一毫秒是否都落在已播并集中。"""
    return union_covered_length(
        merged, segment.start_ms, segment.end_ms
    ) == segment.duration_ms


def segment_coverage(
    track: Track, intervals: Iterable[tuple[int, int]]
) -> list[dict]:
    """逐段给出覆盖毫秒数与是否整段听完（供进度接口/页面展示）。"""
    merged = merge_intervals(intervals)
    result: list[dict] = []
    for seg in track.segments:
        covered_ms = union_covered_length(merged, seg.start_ms, seg.end_ms)
        result.append(
            {
                "no": seg.no,
                "start_ms": seg.start_ms,
                "end_ms": seg.end_ms,
                "duration_ms": seg.duration_ms,
                "point_nos": list(seg.point_nos),
                "covered_ms": covered_ms,
                "fully_heard": covered_ms == seg.duration_ms,
            }
        )
    return result


def heard_segment_numbers(
    track: Track, intervals: Iterable[tuple[int, int]]
) -> list[int]:
    merged = merge_intervals(intervals)
    return [
        seg.no
        for seg in track.segments
        if is_segment_fully_covered(merged, seg)
    ]


def heard_point_numbers(
    track: Track, heard_segment_nos: Iterable[int]
) -> set[int]:
    """听过的整段所讲过的全部要点。同一要点多段重复，任一段听完即算。"""
    heard_seg_set = set(heard_segment_nos)
    points: set[int] = set()
    for seg in track.segments:
        if seg.no in heard_seg_set:
            points.update(seg.point_nos)
    return points


def track_point_numbers(track: Track) -> set[int]:
    points: set[int] = set()
    for seg in track.segments:
        points.update(seg.point_nos)
    return points
