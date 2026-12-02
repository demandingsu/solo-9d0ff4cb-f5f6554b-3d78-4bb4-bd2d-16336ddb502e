"""FastAPI 入口：导览播放器换语言补听单 + 剪辑表换录/版号服务。

启动：``uvicorn app.main:app --host 0.0.0.0 --port 8000``
文档：http://127.0.0.1:8000/docs
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from . import __version__
from .catalog import CATALOG, Exhibit, get_exhibit, get_track
from .config import cors_origins
from .db import (
    INITIAL_VERSION,
    create_session,
    current_version,
    delete_session_intervals,
    delete_track_intervals,
    ensure_session,
    get_db,
    interval_counts_by_version,
    list_sessions,
)
from .schemas import PublishRequest, ReportRequest, SessionCreate
from .seed import DEMO_SESSION_ID, initialize_database
from .service import build_makeup_payload, build_track_state
from .versions import (
    PublishValidationError,
    exhibit_as_dict,
    get_version,
    list_versions,
    publish_version,
    resolve_track,
    validate_replacements,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    yield


app = FastAPI(
    title="导览播放器 · 换语言补听单 + 剪辑表版号 API",
    description=(
        "一件展品两条音轨（每轨 ≤16 个首尾相接音段，逐段含时长与要点编号，"
        "同要点可重复）。SQLite 按会话+音轨+**剪辑表版号**记录半开毫秒区间，"
        "支持乱序/重叠上报；同轨区间并集完整覆盖整段才算听过该段要点，跨轨不可拼接。"
        "取单时精确枚举全部子集，分别返回**总时长最短**与**连续播放块数最少**"
        "两种补听单（块数并列取更短），听齐返回空单。\n\n"
        "**换录演示**：`POST /api/tracks/{track_id}/publish` 换录一段导览并发布新版；"
        "目录/进度/补听单都标出版号。上报带 `version`（缺省为初版 1）按设备播放的"
        "版号校验时间区间；沿用的段搬移已播部分，换录段从零计。发布请求过期或内容"
        "无效时整次退回，现行版不变。"
    ),
    version=__version__,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------

def _track_or_404(track_id: str):
    track = get_track(track_id)
    if track is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "track_not_found", "track_id": track_id},
        )
    return track


def _exhibit_of(track) -> Exhibit:
    exhibit = get_exhibit(track.exhibit_id)
    assert exhibit is not None
    return exhibit


def _resolve_version_or_404(conn, base, version: int | None):
    """把 ``version``（None 或 current 语义）解析为 Track；不存在返回 404。"""
    resolved = current_version(conn, base.id) if version is None else version
    track = resolve_track(conn, base, resolved)
    if track is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "version_not_found",
                "track_id": base.id,
                "version": resolved,
            },
        )
    return track, resolved


def _version_counts(conn, session_id: str, base) -> dict[int, int]:
    return {
        str(version): count
        for version, count in interval_counts_by_version(
            conn, session_id, base.id
        ).items()
    }


# ---------------------------------------------------------------------------
# 系统 / 目录
# ---------------------------------------------------------------------------

@app.get("/api/health", tags=["系统"], summary="健康检查")
def health() -> dict:
    return {"status": "ok", "version": __version__, "demo_session": DEMO_SESSION_ID}


@app.get("/api/catalog", tags=["目录"], summary="完整目录（展品/要点/双轨/音段，现行版）")
def catalog_full(conn=Depends(get_db)) -> dict:
    return {
        "exhibits": [
            exhibit_as_dict(conn, exhibit, with_segments=True)
            for exhibit in CATALOG.values()
        ]
    }


@app.get("/api/exhibits", tags=["目录"], summary="展品列表（不含音段明细，含现行版号）")
def list_exhibits(conn=Depends(get_db)) -> dict:
    return {
        "exhibits": [
            {
                "id": e.id,
                "name": e.name,
                "summary": e.summary,
                "point_count": len(e.points),
                "tracks": [
                    {
                        **t.as_dict(with_segments=False),
                        "version": current_version(conn, t.id),
                    }
                    for t in e.tracks
                ],
            }
            for e in CATALOG.values()
        ]
    }


@app.get("/api/exhibits/{exhibit_id}", tags=["目录"], summary="展品详情（含双轨现行版音段）")
def exhibit_detail(exhibit_id: str, conn=Depends(get_db)) -> dict:
    exhibit = get_exhibit(exhibit_id)
    if exhibit is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "exhibit_not_found", "exhibit_id": exhibit_id},
        )
    return exhibit_as_dict(conn, exhibit, with_segments=True)


@app.get("/api/tracks/{track_id}", tags=["目录"], summary="音轨详情（现行版音段与要点）")
def track_detail(track_id: str, conn=Depends(get_db)) -> dict:
    base = _track_or_404(track_id)
    track = resolve_track(conn, base, None)
    assert track is not None
    return {
        **track.as_dict(with_segments=True),
        "current_version": track.version,
    }


@app.get(
    "/api/tracks/{track_id}/versions",
    tags=["剪辑表"],
    summary="该音轨全部剪辑表版本（升序）与现行版号",
)
def track_versions(track_id: str, conn=Depends(get_db)) -> dict:
    base = _track_or_404(track_id)
    versions = list_versions(conn, base)
    return {
        "track_id": base.id,
        "current_version": current_version(conn, base.id),
        "versions": [v.as_dict(base) for v in versions],
    }


@app.get(
    "/api/tracks/{track_id}/versions/{version}",
    tags=["剪辑表"],
    summary="指定版号的剪辑表（音段、要点与轨长）",
)
def track_version_detail(track_id: str, version: int, conn=Depends(get_db)) -> dict:
    base = _track_or_404(track_id)
    tv = get_version(conn, base, version)
    if tv is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "version_not_found",
                "track_id": base.id,
                "version": version,
            },
        )
    return tv.as_dict(base)


@app.post(
    "/api/tracks/{track_id}/publish",
    tags=["剪辑表"],
    status_code=201,
    summary="换录并发布新版剪辑表（乐观锁；过期或内容无效则整次退回）",
)
def publish_track(
    track_id: str,
    body: PublishRequest,
    conn=Depends(get_db),
) -> dict:
    base = _track_or_404(track_id)
    exhibit = _exhibit_of(base)
    current = current_version(conn, base.id)

    # 1) 乐观锁：请求方看到的当前版号必须就是库中现行版。
    if body.expected_version != current:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "publish_version_stale",
                "message": "发布请求已过期：期望的当前版号与现行版不一致，整次发布退回",
                "track_id": base.id,
                "expected_version": body.expected_version,
                "current_version": current,
            },
        )

    old_tv = get_version(conn, base, current)
    assert old_tv is not None

    # 2) 内容校验（段号/时长/要点），任一无效即整次退回。
    replacements_input = body.replacements or []
    seen: set[int] = set()
    duplicate_nos: list[int] = []
    replacements: dict[int, tuple[int, tuple[int, ...]]] = {}
    for item in replacements_input:
        if item.segment_no in seen:
            duplicate_nos.append(item.segment_no)
            continue
        seen.add(item.segment_no)
        replacements[item.segment_no] = (
            item.duration_ms,
            tuple(item.point_nos),
        )
    if duplicate_nos:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_publish_content",
                "message": "同一段号在发布请求中重复出现，整次发布退回",
                "track_id": base.id,
                "current_version": current,
                "duplicate_segment_nos": sorted(duplicate_nos),
            },
        )
    try:
        validate_replacements(exhibit, old_tv.segments, replacements)
    except PublishValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": exc.code,
                "message": "发布内容无效，整次发布退回，现行版与进度不变",
                "track_id": base.id,
                "current_version": current,
                "rejected": exc.details,
            },
        ) from exc

    # 3) 原子发布：搬移沿用段进度 + 写版本行，同一事务；异常整体回滚。
    try:
        new_tv, carry = publish_version(
            conn,
            base,
            expected_version=current,
            replacements=replacements,
            exhibit=exhibit,
        )
        conn.commit()
    except PublishValidationError as exc:  # 防御：理论上已在前置校验拦住
        conn.rollback()
        raise HTTPException(
            status_code=422,
            detail={
                "code": exc.code,
                "message": "发布内容无效，整次发布退回",
                "track_id": base.id,
                "current_version": current,
                "rejected": exc.details,
            },
        ) from exc
    except Exception:
        conn.rollback()
        raise

    return {
        "code": "published",
        "track_id": base.id,
        "exhibit_id": base.exhibit_id,
        "previous_version": current,
        "current_version": new_tv.version,
        "replaced_segment_nos": carry["replaced_segment_nos"],
        "kept_segment_nos": carry["kept_segment_nos"],
        "carried_intervals": carry["carried_intervals"],
        "carry_summary": carry["sessions"],
        "total_duration_ms": new_tv.total_ms,
        "segments": [seg.as_dict() for seg in new_tv.segments],
    }


# ---------------------------------------------------------------------------
# 会话
# ---------------------------------------------------------------------------

@app.post("/api/sessions", tags=["会话"], status_code=201, summary="创建会话")
def post_session(body: SessionCreate, conn=Depends(get_db)) -> dict:
    session_id = body.id or f"s-{uuid.uuid4().hex[:12]}"
    if body.id and any(s["id"] == session_id for s in list_sessions(conn)):
        raise HTTPException(
            status_code=409,
            detail={"code": "session_exists", "session_id": session_id},
        )
    return create_session(conn, session_id, body.label)


@app.get("/api/sessions", tags=["会话"], summary="会话列表（含区间/音轨计数）")
def get_sessions(conn=Depends(get_db)) -> dict:
    return {"sessions": list_sessions(conn)}


# ---------------------------------------------------------------------------
# 上报 / 进度
# ---------------------------------------------------------------------------

@app.post(
    "/api/progress/reports",
    tags=["进度上报"],
    status_code=201,
    summary="上报已播毫秒区间（按设备播放的版号；缺省为初版 1）",
)
def post_reports(body: ReportRequest, conn=Depends(get_db)) -> dict:
    base = _track_or_404(body.track_id)
    # 未带版号 -> 初版 1（旧库记录同样解释为初版）。
    version = INITIAL_VERSION if body.version is None else body.version
    track = resolve_track(conn, base, version)
    if track is None:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "version_not_found",
                "message": "上报的剪辑表版号不存在，整批退回",
                "track_id": base.id,
                "version": version,
            },
        )

    intervals = [(iv.start_ms, iv.end_ms) for iv in body.intervals]  # type: ignore[union-attr]
    rejected: list[dict] = []
    for start_ms, end_ms in intervals:
        reasons = []
        if start_ms < 0:
            reasons.append("start_negative")
        if end_ms > track.total_ms:
            reasons.append("end_beyond_track")
        if end_ms <= start_ms:
            reasons.append("empty_or_reversed")
        if reasons:
            rejected.append(
                {
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "reasons": reasons,
                    "track_total_duration_ms": track.total_ms,
                    "version": version,
                }
            )
    if rejected:
        # 越界整批退回：一条都不写，既有进度保持不变。
        raise HTTPException(
            status_code=422,
            detail={
                "code": "interval_out_of_bounds",
                "message": "存在越界或非法区间，整批上报已退回，进度未改变",
                "track_id": track.id,
                "version": version,
                "track_total_duration_ms": track.total_ms,
                "rejected": rejected,
                "accepted_count": 0,
            },
        )

    ensure_session(conn, body.session_id, body.label)
    inserted_ids: list[int] = []
    for start_ms, end_ms in intervals:
        cur = conn.execute(
            "INSERT INTO play_intervals "
            "(session_id, track_id, version, start_ms, end_ms) "
            "VALUES (?, ?, ?, ?, ?)",
            (body.session_id, track.id, version, start_ms, end_ms),
        )
        inserted_ids.append(int(cur.lastrowid))

    state = build_track_state(
        conn, body.session_id, track, version=version,
        stored_interval_counts=_version_counts(conn, body.session_id, base),
    )
    return {
        "code": "accepted",
        "session_id": body.session_id,
        "track_id": track.id,
        "version": version,
        "inserted_count": len(intervals),
        "inserted_ids": inserted_ids,
        "accepted_intervals": [
            {"start_ms": s, "end_ms": e} for s, e in intervals
        ],
        "progress": state,
    }


@app.get(
    "/api/progress/{session_id}/tracks/{track_id}",
    tags=["进度查询"],
    summary="查询某会话在某音轨某版号上的区间合并与逐段听取状态",
)
def get_progress(
    session_id: str,
    track_id: str,
    version: int | None = Query(
        default=None, ge=1,
        description="剪辑表版号；缺省按现行版",
    ),
    conn=Depends(get_db),
) -> dict:
    base = _track_or_404(track_id)
    track, resolved = _resolve_version_or_404(conn, base, version)
    return build_track_state(
        conn, session_id, track, version=resolved,
        stored_interval_counts=_version_counts(conn, session_id, base),
    )


@app.delete(
    "/api/progress/{session_id}/tracks/{track_id}",
    tags=["进度查询"],
    summary="清空某会话在某音轨上全部版号的上报（测试/重试有用）",
)
def delete_progress(session_id: str, track_id: str, conn=Depends(get_db)) -> dict:
    base = _track_or_404(track_id)
    deleted = delete_track_intervals(conn, session_id, base.id)
    return {
        "code": "deleted",
        "session_id": session_id,
        "track_id": base.id,
        "deleted_intervals": deleted,
    }


@app.post(
    "/api/sessions/{session_id}/reset",
    tags=["会话"],
    summary="清空某会话所有音轨的上报（保留会话行）",
)
def reset_session(session_id: str, conn=Depends(get_db)) -> dict:
    deleted = delete_session_intervals(conn, session_id)
    return {"code": "reset", "session_id": session_id, "deleted_intervals": deleted}


# ---------------------------------------------------------------------------
# 补听单
# ---------------------------------------------------------------------------

@app.get(
    "/api/makeup-list",
    tags=["补听单"],
    summary="取指定音轨某版的两种补听单（最短时长 / 最少块数；缺省现行版）",
)
def get_makeup_list(
    session_id: str = Query(..., description="会话 ID，样例可用 demo"),
    track_id: str = Query(..., description="音轨 ID，如 tr-bianzhong-zh"),
    version: int | None = Query(
        default=None, ge=1,
        description="剪辑表版号；缺省按现行版",
    ),
    objective: Literal["both", "duration", "blocks"] = Query(
        default="both",
        description="both=同时返回两种单；duration=仅最短时长；blocks=仅最少块数",
    ),
    conn=Depends(get_db),
) -> dict:
    base = _track_or_404(track_id)
    track, resolved = _resolve_version_or_404(conn, base, version)
    payload = build_makeup_payload(
        conn, session_id, track, version=resolved,
        stored_interval_counts=_version_counts(conn, session_id, base),
    )
    if objective == "both":
        return payload
    list_key = "shortest_duration" if objective == "duration" else "min_blocks"
    return {
        "generated_at": payload["generated_at"],
        "session_id": session_id,
        "track_id": track.id,
        "version": resolved,
        "objective": objective,
        "all_heard": payload["all_heard"],
        "unheard_point_nos": payload["unheard_point_nos"],
        "interval_source_counts": payload["interval_source_counts"],
        "stored_interval_counts": payload["stored_interval_counts"],
        "list": payload[list_key],
    }


# 语义别名：复数路径同样可用。
app.add_api_route(
    "/api/makeup-lists",
    get_makeup_list,
    methods=["GET"],
    tags=["补听单"],
    summary="（别名）取指定音轨的两种补听单",
)


@app.get(
    "/api/sessions/{session_id}/exhibits/{exhibit_id}/makeup",
    tags=["补听单"],
    summary="一次取一件展品两条音轨各自的补听单（换轨对比；缺省现行版）",
)
def get_exhibit_makeup(
    session_id: str,
    exhibit_id: str,
    version: int | None = Query(
        default=None, ge=1,
        description="剪辑表版号；缺省按各轨现行版",
    ),
    conn=Depends(get_db),
) -> dict:
    exhibit = get_exhibit(exhibit_id)
    if exhibit is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "exhibit_not_found", "exhibit_id": exhibit_id},
        )
    tracks_payload = []
    for base in exhibit.tracks:
        track, resolved = _resolve_version_or_404(conn, base, version)
        tracks_payload.append(
            build_makeup_payload(
                conn, session_id, track, version=resolved,
                stored_interval_counts=_version_counts(conn, session_id, base),
            )
        )
    return {
        "session_id": session_id,
        "exhibit": {
            "id": exhibit.id,
            "name": exhibit.name,
            "points": [p.__dict__ for p in exhibit.points],
        },
        "tracks": tracks_payload,
    }


@app.get("/", include_in_schema=False, summary="极简试用页面")
def index_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
