"""区间合并与整段覆盖判定的单元测试（含半段不可凑整的边界）。"""

from app.catalog import Segment, Track
from app.progress import (
    merge_intervals,
    segment_coverage,
    union_covered_length,
)


def make_track(segments: list[Segment], track_id: str = "t") -> Track:
    return Track(
        id=track_id, exhibit_id="e", language="zh", label="t",
        segments=tuple(segments),
    )


def seg(no: int, start: int, end: int, points=(1,)) -> Segment:
    return Segment(
        no=no, duration_ms=end - start, point_nos=tuple(points),
        start_ms=start, end_ms=end,
    )


def test_merge_sorts_and_merges_overlap_and_touch():
    merged = merge_intervals([(10, 20), (0, 10), (15, 25), (30, 40)])
    # [0,10) 与 [10,20) 相接合并；[15,25) 与 [10,20) 重叠 -> [0,25)
    assert merged == [(0, 25), (30, 40)]


def test_merge_duplicates_and_unsorted():
    assert merge_intervals([(50, 60), (0, 10), (0, 10), (10, 50)]) == [(0, 60)]


def test_half_open_touching_intervals_cover_segment():
    s = seg(1, 0, 1000)
    assert union_covered_length(
        merge_intervals([(0, 500), (500, 1000)]), 0, 1000
    ) == 1000
    cov = segment_coverage(make_track([s]), [(0, 500), (500, 1000)])
    assert cov[0]["fully_heard"] is True
    assert cov[0]["covered_ms"] == 1000


def test_missing_one_millisecond_is_not_full():
    s = seg(1, 0, 1000)
    # 覆盖到 999 为止（半开终点 999），缺 [999,1000)
    cov = segment_coverage(make_track([s]), [(0, 500), (500, 999)])
    assert cov[0]["covered_ms"] == 999
    assert cov[0]["fully_heard"] is False


def test_overlapping_reports_union_counts_once():
    s = seg(1, 1000, 2000)
    cov = segment_coverage(
        make_track([s]), [(1000, 1600), (1400, 2000), (1200, 1500)]
    )
    assert cov[0]["fully_heard"] is True


def test_partial_pieces_from_two_tracks_never_combine():
    """跨轨互不影响：两条轨各有半段，任何一条都不算整段听过。"""
    zh = make_track([seg(1, 0, 1000, (1,))], track_id="zh")
    en = make_track([seg(1, 0, 1000, (1,))], track_id="en")
    zh_cov = segment_coverage(zh, [(0, 400)])
    en_cov = segment_coverage(en, [(600, 1000)])
    assert zh_cov[0]["fully_heard"] is False
    assert en_cov[0]["fully_heard"] is False
