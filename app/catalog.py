"""样例目录：一件展品、两条语言音轨、每轨至多 16 个首尾相接的音段。

所有时间单位均为毫秒（ms），区间一律半开 ``[start_ms, end_ms)``。
音段在轨内按 ``no``（从 1 开始）严格首尾相接：第 i 段的起点等于之前各段
时长之和。要点（point）以展品为单位编号，同一要点允许在同一轨的多个音段
中重复出现（换语言后两轨共享同一套要点编号语义）。
"""

from __future__ import annotations

from dataclasses import dataclass, field


MAX_SEGMENTS_PER_TRACK = 16


@dataclass(frozen=True)
class Point:
    no: int
    title: str
    title_en: str = ""


@dataclass(frozen=True)
class Segment:
    """一个音段。``start_ms/end_ms`` 由相邻时长累加得到。"""

    no: int
    duration_ms: int
    point_nos: tuple[int, ...]
    start_ms: int = 0
    end_ms: int = 0

    def as_dict(self) -> dict:
        return {
            "no": self.no,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "duration_ms": self.duration_ms,
            "point_nos": list(self.point_nos),
        }


@dataclass(frozen=True)
class Track:
    id: str
    exhibit_id: str
    language: str
    label: str
    segments: tuple[Segment, ...] = field(default_factory=tuple)
    #: 剪辑表版本号。静态目录里的对象是初版（1）；运行时对象按库中现行版构造。
    version: int = 1

    @property
    def total_ms(self) -> int:
        return sum(seg.duration_ms for seg in self.segments)

    @property
    def segment_count(self) -> int:
        return len(self.segments)

    def segment(self, no: int) -> Segment:
        return self.segments[no - 1]

    def as_dict(self, *, with_segments: bool = True) -> dict:
        data = {
            "id": self.id,
            "exhibit_id": self.exhibit_id,
            "language": self.language,
            "label": self.label,
            "version": self.version,
            "segment_count": self.segment_count,
            "total_duration_ms": self.total_ms,
        }
        if with_segments:
            data["segments"] = [s.as_dict() for s in self.segments]
        return data


@dataclass(frozen=True)
class Exhibit:
    id: str
    name: str
    summary: str
    points: tuple[Point, ...]
    tracks: tuple[Track, ...]

    def point(self, no: int) -> Point:
        return self.points[no - 1]

    def as_dict(self, *, with_segments: bool = True) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "summary": self.summary,
            "points": [
                {"no": p.no, "title": p.title, "title_en": p.title_en}
                for p in self.points
            ],
            "tracks": [t.as_dict(with_segments=with_segments) for t in self.tracks],
        }


def _build_segments(raw: list[tuple[int, tuple[int, ...]]]) -> tuple[Segment, ...]:
    """从 ``(duration_ms, point_nos)`` 列表构造首尾相接的音段并累加时间轴。"""
    segments: list[Segment] = []
    cursor = 0
    for index, (duration_ms, point_nos) in enumerate(raw, start=1):
        if not isinstance(duration_ms, int) or isinstance(duration_ms, bool):
            raise ValueError(f"segment {index}: duration_ms must be int")
        if duration_ms <= 0:
            raise ValueError(f"segment {index}: duration_ms must be positive")
        if not point_nos:
            raise ValueError(f"segment {index}: point_nos must not be empty")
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


# ---------------------------------------------------------------------------
# 样例目录：青铜编钟展项，中文轨 8 段、英文轨 7 段（均 <= 16）。
# 时长刻意让两种优化给出不同的单，并在「迟到上报」场景里触发块数并列取短。
# ---------------------------------------------------------------------------

_POINTS = (
    Point(1, "年代与出土", "Date and discovery"),
    Point(2, "器形与用途", "Form and function"),
    Point(3, "纹饰与音律", "Ornament and musical scales"),
    Point(4, "铸造工艺", "Casting technique"),
    Point(5, "铭文与史料", "Inscriptions and sources"),
    Point(6, "历史价值", "Historical value"),
)

_ZH_SEGMENTS = _build_segments(
    [
        (10_000, (1,)),          # 段1 [0,10000)
        (16_000, (2, 3)),        # 段2 [10000,26000)
        (6_000, (3,)),           # 段3 [26000,32000)  要点3 重复
        (20_000, (4, 5)),        # 段4 [32000,52000)
        (8_000, (5,)),           # 段5 [52000,60000)  要点5 重复
        (14_000, (6, 1)),        # 段6 [60000,74000)  要点6/1
        (12_000, (2,)),          # 段7 [74000,86000)  要点2 重复
        (18_000, (6,)),          # 段8 [86000,104000) 要点6 重复
    ]
)

_EN_SEGMENTS = _build_segments(
    [
        (12_000, (1, 2)),        # 段1 [0,12000)
        (14_000, (3,)),          # 段2 [12000,26000)
        (18_000, (3, 4)),        # 段3 [26000,44000)  要点3 重复
        (10_000, (5,)),          # 段4 [44000,54000)
        (16_000, (5, 6)),        # 段5 [54000,70000)  要点5/6
        (20_000, (6, 1)),        # 段6 [70000,90000)  要点6/1
        (15_000, (2,)),          # 段7 [90000,105000) 要点2 重复
    ]
)

SAMPLE_EXHIBIT = Exhibit(
    id="ex-bianzhong",
    name="青铜礼乐 · 曾侯乙编钟",
    summary=(
        "一件展品配中文、英文两条音轨；每轨由若干首尾相接的音段组成，"
        "每段标注时长与要点编号，同一要点会在多段中重复讲解。"
    ),
    points=_POINTS,
    tracks=(
        Track(
            id="tr-bianzhong-zh",
            exhibit_id="ex-bianzhong",
            language="zh-CN",
            label="中文导览",
            segments=_ZH_SEGMENTS,
        ),
        Track(
            id="tr-bianzhong-en",
            exhibit_id="ex-bianzhong",
            language="en",
            label="English Guide",
            segments=_EN_SEGMENTS,
        ),
    ),
)

CATALOG: dict[str, Exhibit] = {SAMPLE_EXHIBIT.id: SAMPLE_EXHIBIT}
TRACK_INDEX: dict[str, Track] = {
    track.id: track for exhibit in CATALOG.values() for track in exhibit.tracks
}


def validate_catalog(exhibit: Exhibit) -> None:
    """启动时校验目录满足题面约束，不满足直接 fail fast。"""
    if len(exhibit.tracks) != 2:
        raise ValueError(f"exhibit {exhibit.id} must have exactly 2 tracks")
    point_nos = {p.no for p in exhibit.points}
    for track in exhibit.tracks:
        n = len(track.segments)
        if not 1 <= n <= MAX_SEGMENTS_PER_TRACK:
            raise ValueError(
                f"track {track.id}: segment count {n} out of 1..{MAX_SEGMENTS_PER_TRACK}"
            )
        expected_start = 0
        for ordinal, seg in enumerate(track.segments, start=1):
            if seg.no != ordinal:
                raise ValueError(
                    f"track {track.id}: segment numbering must be 1..{n} in order"
                )
            if seg.start_ms != expected_start:
                raise ValueError(
                    f"track {track.id} segment {seg.no}: not contiguous "
                    f"(start {seg.start_ms} != expected {expected_start})"
                )
            if seg.end_ms != seg.start_ms + seg.duration_ms:
                raise ValueError(f"track {track.id} segment {seg.no}: end/duration mismatch")
            if not set(seg.point_nos).issubset(point_nos):
                raise ValueError(
                    f"track {track.id} segment {seg.no}: unknown point "
                    f"{set(seg.point_nos) - point_nos}"
                )
            expected_start = seg.end_ms
        if track.total_ms != expected_start:
            raise ValueError(f"track {track.id}: timeline tail mismatch")


for _exhibit in CATALOG.values():
    validate_catalog(_exhibit)


def get_exhibit(exhibit_id: str) -> Exhibit | None:
    return CATALOG.get(exhibit_id)


def get_track(track_id: str) -> Track | None:
    return TRACK_INDEX.get(track_id)
