"""补听单优化器。

问题形式化
----------
给定指定音轨的 ``n`` 个（n <= 16）首尾相接音段，每段有正时长与若干要点；
给定该轨**尚未听取**的要点集合 ``U``，从全部音段中选一个子集 ``S``，
要求 ``U`` 中每个要点至少被一个入选段讲到（集合覆盖）。入选段按原轨段号
升序输出。

两个目标分别求全局最优（2^n 枚举，n=16 仅 65536 个子集）：

1. ``shortest_duration``：``min Σ duration``；时长并列时取块数更少、
   段号序列字典序更小的方案（确定性兜底）。
2. ``min_blocks``：先 ``min 连续播放块数``，块数并列时按题面取总时长更短者；
   仍并列再取段号序列字典序更小者。

块的定义：入选段在原轨上段号连续（如入选 {2,3,4,6} -> 块 [2,3,4] 与 [6]，
共 2 块）。因此为把两个相邻入选段连成一块，允许选入本身不覆盖任何未听要点
的衔接段——它仍是合法补听单，时长计入目标与并列比较。

听齐（``U`` 为空）时两个目标都直接返回空单。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from .catalog import Track


@dataclass(frozen=True)
class Plan:
    segment_nos: tuple[int, ...]
    total_duration_ms: int
    block_count: int
    runs: tuple[tuple[int, ...], ...] = field(default_factory=tuple)
    covered_point_nos: tuple[int, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict:
        return {
            "segment_nos": list(self.segment_nos),
            "total_duration_ms": self.total_duration_ms,
            "block_count": self.block_count,
            "blocks": [
                {
                    "block_no": idx,
                    "segment_nos": list(run),
                    "duration_ms": None,  # 由 service 层按目录填充
                }
                for idx, run in enumerate(self.runs, start=1)
            ],
            "covered_point_nos": list(self.covered_point_nos),
        }


def runs_of(segment_nos: Sequence[int] | tuple[int, ...]) -> tuple[tuple[int, ...], ...]:
    """把升序段号切分为若干段号连续的 run（即播放块）。"""
    if not segment_nos:
        return ()
    runs: list[tuple[int, ...]] = []
    current: list[int] = [segment_nos[0]]
    for no in segment_nos[1:]:
        if no == current[-1] + 1:
            current.append(no)
        else:
            runs.append(tuple(current))
            current = [no]
    runs.append(tuple(current))
    return tuple(runs)


def _build_plan(track: Track, chosen_indexes: tuple[int, ...]) -> Plan:
    segments = track.segments
    nos = tuple(segments[i].no for i in chosen_indexes)
    duration = sum(segments[i].duration_ms for i in chosen_indexes)
    covered: set[int] = set()
    for i in chosen_indexes:
        covered.update(segments[i].point_nos)
    runs = runs_of(nos)
    return Plan(
        segment_nos=nos,
        total_duration_ms=duration,
        block_count=len(runs),
        runs=runs,
        covered_point_nos=tuple(sorted(covered)),
    )


def enumerate_feasible_plans(
    track: Track, required_points: set[int] | frozenset[int]
) -> list[Plan]:
    """枚举所有覆盖 ``required_points`` 的子集方案。"""
    required = frozenset(required_points)
    n = len(track.segments)
    # 预计算每段的要点位掩码，加速覆盖判定。
    point_bit: dict[int, int] = {}
    for seg in track.segments:
        for p in seg.point_nos:
            if p not in point_bit:
                point_bit[p] = 1 << len(point_bit)
    required_mask = 0
    for p in required:
        required_mask |= point_bit.get(p, 0)
    seg_masks = [
        sum(point_bit[p] for p in seg.point_nos) for seg in track.segments
    ]

    plans: list[Plan] = []
    for mask in range(1 << n):
        covered_mask = 0
        chosen: list[int] = []
        for i in range(n):
            if mask & (1 << i):
                chosen.append(i)
                covered_mask |= seg_masks[i]
        if (covered_mask & required_mask) == required_mask:
            plans.append(_build_plan(track, tuple(chosen)))
    return plans


def empty_plan() -> Plan:
    return Plan(
        segment_nos=(),
        total_duration_ms=0,
        block_count=0,
        runs=(),
        covered_point_nos=(),
    )


def shortest_duration_plan(track: Track, required_points: set[int]) -> Plan:
    """目标一：总时长最短；并列 -> 块数更少 -> 段号字典序更小。"""
    if not required_points:
        return empty_plan()
    plans = enumerate_feasible_plans(track, required_points)
    return min(
        plans,
        key=lambda p: (
            p.total_duration_ms,
            p.block_count,
            p.segment_nos,
        ),
    )


def min_blocks_plan(track: Track, required_points: set[int]) -> Plan:
    """目标二：块数最少；并列按题面取总时长更短；再并列取段号字典序。"""
    if not required_points:
        return empty_plan()
    plans = enumerate_feasible_plans(track, required_points)
    return min(
        plans,
        key=lambda p: (
            p.block_count,
            p.total_duration_ms,
            p.segment_nos,
        ),
    )


def compute_both_plans(
    track: Track, required_points: set[int]
) -> tuple[Plan, Plan]:
    """一次枚举、两套选优，返回 ``(最短时长单, 最少块数单)``。"""
    if not required_points:
        return empty_plan(), empty_plan()
    plans = enumerate_feasible_plans(track, required_points)
    shortest = min(
        plans,
        key=lambda p: (p.total_duration_ms, p.block_count, p.segment_nos),
    )
    min_blocks = min(
        plans,
        key=lambda p: (p.block_count, p.total_duration_ms, p.segment_nos),
    )
    return shortest, min_blocks
