"""补听单优化器测试：手工边界用例 + 独立枚举 oracle 随机对拍。"""

import random

import pytest

from app.catalog import Segment, Track
from app.planner import (
    compute_both_plans,
    min_blocks_plan,
    shortest_duration_plan,
    runs_of,
)


def build_track(spec: list[tuple[int, tuple[int, ...]]], track_id: str = "t") -> Track:
    """spec: [(duration_ms, point_nos), ...]，自动累加首尾相接时间轴。"""
    segments = []
    cursor = 0
    for no, (duration, points) in enumerate(spec, start=1):
        segments.append(
            Segment(
                no=no, duration_ms=duration, point_nos=tuple(points),
                start_ms=cursor, end_ms=cursor + duration,
            )
        )
        cursor += duration
    return Track(id=track_id, exhibit_id="e", language="zh", label="t",
                 segments=tuple(segments))


def test_runs_basic():
    assert runs_of((2, 4, 6)) == ((2,), (4,), (6,))
    assert runs_of((2, 3, 4, 6)) == ((2, 3, 4), (6,))
    assert runs_of(()) == ()
    assert runs_of((1, 2, 3)) == ((1, 2, 3),)


def test_empty_required_returns_empty_plan():
    track = build_track([(10, (1,)), (20, (2,))])
    s, b = compute_both_plans(track, set())
    assert s.segment_nos == () and s.block_count == 0 and s.total_duration_ms == 0
    assert b.segment_nos == () and b.block_count == 0


def test_shortest_picks_cheap_cover_even_if_more_blocks():
    # U={1,3}：{段1,段3} 时长 110、2 块；{段1,段2,段3} 时长 111、1 块。
    track = build_track([(100, (1,)), (1, (2,)), (10, (3,))])
    shortest = shortest_duration_plan(track, {1, 3})
    assert shortest.segment_nos == (1, 3)
    assert shortest.total_duration_ms == 110
    assert shortest.block_count == 2


def test_min_blocks_uses_bridge_segment_and_charge_duration():
    track = build_track([(100, (1,)), (1, (2,)), (10, (3,))])
    minb = min_blocks_plan(track, {1, 3})
    # 选入不覆盖未听要点的衔接段 2，把两块连成一块
    assert minb.segment_nos == (1, 2, 3)
    assert minb.block_count == 1
    assert minb.total_duration_ms == 111
    assert minb.runs == ((1, 2, 3),)


def test_min_blocks_tie_breaks_by_shorter_duration():
    # U={1}：段1 与段2 都是单块方案，块数并列 -> 取更短的段2（10ms）
    track = build_track([(1000, (1,)), (10, (1,)), (5, (2,))])
    minb = min_blocks_plan(track, {1})
    assert minb.segment_nos == (2,)
    assert minb.total_duration_ms == 10
    assert minb.block_count == 1


def test_repeated_point_means_one_heard_segment_suffices():
    # 要点1 在段1（贵）和段3（便宜）重复；只需覆盖 U={1}，取便宜的段3。
    track = build_track([(100, (1,)), (50, (2,)), (7, (1, 2))])
    shortest = shortest_duration_plan(track, {1})
    assert shortest.segment_nos == (3,)
    assert shortest.total_duration_ms == 7


# ---------------------------------------------------------------------------
# 独立 oracle：用 itertools 重新表达枚举与选优，和实现对拍随机目录。
# ---------------------------------------------------------------------------

def oracle(track: Track, required: set[int], objective: str) -> tuple[tuple[int, ...], int]:
    n = len(track.segments)
    best_key = None
    best_nos = None
    for mask in range(1 << n):
        chosen = [i for i in range(n) if mask & (1 << i)]
        covered = {p for i in chosen for p in track.segments[i].point_nos}
        if not required.issubset(covered):
            continue
        nos = tuple(track.segments[i].no for i in chosen)
        duration = sum(track.segments[i].duration_ms for i in chosen)
        blocks = len(runs_of(nos))
        if objective == "duration":
            key = (duration, blocks, nos)
        else:
            key = (blocks, duration, nos)
        if best_key is None or key < best_key:
            best_key = key
            best_nos = nos
    return best_nos, best_key[0] if objective == "duration" else best_key[1]


@pytest.mark.parametrize("seed", range(60))
def test_random_catalog_matches_oracle(seed):
    rng = random.Random(seed)
    n = rng.randint(1, 7)
    point_pool = list(range(1, rng.randint(2, 6) + 1))
    spec = []
    for _ in range(n):
        k = rng.randint(1, 3)
        pts = tuple(rng.sample(point_pool, k=min(k, len(point_pool))))
        spec.append((rng.randint(1, 100), pts))
    track = build_track(spec)
    referenced = sorted({p for _, pts in spec for p in pts})
    required = set(rng.sample(referenced, k=rng.randint(1, len(referenced))))

    s_plan, b_plan = compute_both_plans(track, required)
    exp_s_nos, exp_s_dur = oracle(track, required, "duration")
    exp_b_nos, exp_b_dur = oracle(track, required, "blocks")

    assert s_plan.segment_nos == exp_s_nos
    assert s_plan.total_duration_ms == exp_s_dur
    assert b_plan.segment_nos == exp_b_nos
    assert b_plan.total_duration_ms == exp_b_dur

    # 可行性不变量：两个单都覆盖全部未听要点
    for plan in (s_plan, b_plan):
        covered = {p for no in plan.segment_nos for p in track.segment(no).point_nos}
        assert required.issubset(covered)
        # 段号严格升序
        assert list(plan.segment_nos) == sorted(plan.segment_nos)
        assert plan.block_count == len(plan.runs)
