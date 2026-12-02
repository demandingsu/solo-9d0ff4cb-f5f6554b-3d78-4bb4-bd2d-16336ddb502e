"""FastAPI 入口：导览播放器换语言补听单服务。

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
from .catalog import CATALOG, get_exhibit, get_track
from .config import cors_origins
from .db import (
    create_session,
    delete_session_intervals,
    delete_track_intervals,
    ensure_session,
    get_db,
    list_sessions,
)
from .schemas import ReportRequest, SessionCreate
from .seed import DEMO_SESSION_ID, initialize_database
from .service import build_makeup_payload, build_track_state

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    yield


app = FastAPI(
    title="导览播放器 · 换语言补听单 API",
    description=(
        "一件展品两条音轨（每轨 ≤16 个首尾相接音段，逐段含时长与要点编号，"
        "同要点可重复）。SQLite 按会话+音轨记录半开毫秒区间，支持乱序/重叠上报；"
        "同轨区间并集完整覆盖整段才算听过该段要点，跨轨不可拼接。"
        "取单时精确枚举全部子集，分别返回**总时长最短**与**连续播放块数最少**"
        "两种补听单（块数并列取更短），听齐返回空单。\n\n"
        "试用建议：打开 `/docs`，先用 `GET /api/makeup-list`（session_id=`demo`, "
        "track_id=`tr-bianzhong-zh`）看中文两种单；再把 track_id 换成 "
        "`tr-bianzhong-en` 体验换轨；用 `POST /api/progress/reports` 上报后重新取单。"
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


@app.get("/api/health", tags=["系统"], summary="健康检查")
def health() -> dict:
    return {"status": "ok", "version": __version__, "demo_session": DEMO_SESSION_ID}


@app.get("/api/catalog", tags=["目录"], summary="完整样例目录（展品/要点/双轨/音段）")
def catalog_full() -> dict:
    return {
        "exhibits": [exhibit.as_dict(with_segments=True) for exhibit in CATALOG.values()]
    }


@app.get("/api/exhibits", tags=["目录"], summary="展品列表（不含音段明细）")
def list_exhibits() -> dict:
    return {
        "exhibits": [
            {
                "id": e.id,
                "name": e.name,
                "summary": e.summary,
                "point_count": len(e.points),
                "tracks": [t.as_dict(with_segments=False) for t in e.tracks],
            }
            for e in CATALOG.values()
        ]
    }


@app.get("/api/exhibits/{exhibit_id}", tags=["目录"], summary="展品详情（含双轨音段）")
def exhibit_detail(exhibit_id: str) -> dict:
    exhibit = get_exhibit(exhibit_id)
    if exhibit is None:
        raise HTTPException(status_code=404, detail={"code": "exhibit_not_found",
                                                     "exhibit_id": exhibit_id})
    return exhibit.as_dict(with_segments=True)


@app.get("/api/tracks/{track_id}", tags=["目录"], summary="音轨详情（音段时间轴与要点）")
def track_detail(track_id: str) -> dict:
    track = get_track(track_id)
    if track is None:
        raise HTTPException(status_code=404, detail={"code": "track_not_found",
                                                    "track_id": track_id})
    return track.as_dict(with_segments=True)


@app.post("/api/sessions", tags=["会话"], status_code=201, summary="创建会话")
def post_session(body: SessionCreate, conn=Depends(get_db)) -> dict:
    session_id = body.id or f"s-{uuid.uuid4().hex[:12]}"
    if body.id and any(s["id"] == session_id for s in list_sessions(conn)):
        raise HTTPException(status_code=409, detail={"code": "session_exists",
                                                     "session_id": session_id})
    return create_session(conn, session_id, body.label)


@app.get("/api/sessions", tags=["会话"], summary="会话列表（含区间/音轨计数）")
def get_sessions(conn=Depends(get_db)) -> dict:
    return {"sessions": list_sessions(conn)}


@app.post(
    "/api/progress/reports",
    tags=["进度上报"],
    status_code=201,
    summary="上报已播毫秒区间（支持单条/批量、乱序、重叠）",
)
def post_reports(body: ReportRequest, conn=Depends(get_db)) -> dict:
    track = get_track(body.track_id)
    if track is None:
        raise HTTPException(status_code=404,
                            detail={"code": "track_not_found", "track_id": body.track_id})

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
                "track_total_duration_ms": track.total_ms,
                "rejected": rejected,
                "accepted_count": 0,
            },
        )

    ensure_session(conn, body.session_id, body.label)
    inserted_ids: list[int] = []
    for start_ms, end_ms in intervals:
        cur = conn.execute(
            "INSERT INTO play_intervals (session_id, track_id, start_ms, end_ms) "
            "VALUES (?, ?, ?, ?)",
            (body.session_id, track.id, start_ms, end_ms),
        )
        inserted_ids.append(int(cur.lastrowid))

    state = build_track_state(conn, body.session_id, track)
    return {
        "code": "accepted",
        "session_id": body.session_id,
        "track_id": track.id,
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
    summary="查询某会话在某音轨上的区间合并与逐段听取状态",
)
def get_progress(session_id: str, track_id: str, conn=Depends(get_db)) -> dict:
    track = get_track(track_id)
    if track is None:
        raise HTTPException(status_code=404,
                            detail={"code": "track_not_found", "track_id": track_id})
    return build_track_state(conn, session_id, track)


@app.delete(
    "/api/progress/{session_id}/tracks/{track_id}",
    tags=["进度查询"],
    summary="清空某会话在某音轨上的全部上报（测试/重试有用）",
)
def delete_progress(session_id: str, track_id: str, conn=Depends(get_db)) -> dict:
    track = get_track(track_id)
    if track is None:
        raise HTTPException(status_code=404,
                            detail={"code": "track_not_found", "track_id": track_id})
    deleted = delete_track_intervals(conn, session_id, track.id)
    return {"code": "deleted", "session_id": session_id, "track_id": track.id,
            "deleted_intervals": deleted}


@app.post(
    "/api/sessions/{session_id}/reset",
    tags=["会话"],
    summary="清空某会话所有音轨的上报（保留会话行）",
)
def reset_session(session_id: str, conn=Depends(get_db)) -> dict:
    deleted = delete_session_intervals(conn, session_id)
    return {"code": "reset", "session_id": session_id, "deleted_intervals": deleted}


@app.get(
    "/api/makeup-list",
    tags=["补听单"],
    summary="取指定音轨的两种补听单（最短时长 / 最少块数）",
)
def get_makeup_list(
    session_id: str = Query(..., description="会话 ID，样例可用 demo"),
    track_id: str = Query(..., description="音轨 ID，如 tr-bianzhong-zh"),
    objective: Literal["both", "duration", "blocks"] = Query(
        default="both",
        description="both=同时返回两种单；duration=仅最短时长；blocks=仅最少块数",
    ),
    conn=Depends(get_db),
) -> dict:
    track = get_track(track_id)
    if track is None:
        raise HTTPException(status_code=404,
                            detail={"code": "track_not_found", "track_id": track_id})
    payload = build_makeup_payload(conn, session_id, track)
    if objective == "both":
        return payload
    if objective == "duration":
        return {
            "generated_at": payload["generated_at"],
            "session_id": session_id,
            "track_id": track.id,
            "objective": "duration",
            "all_heard": payload["all_heard"],
            "unheard_point_nos": payload["unheard_point_nos"],
            "list": payload["shortest_duration"],
        }
    return {
        "generated_at": payload["generated_at"],
        "session_id": session_id,
        "track_id": track.id,
        "objective": "blocks",
        "all_heard": payload["all_heard"],
        "unheard_point_nos": payload["unheard_point_nos"],
        "list": payload["min_blocks"],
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
    summary="一次取一件展品两条音轨各自的补听单（换轨对比视图）",
)
def get_exhibit_makeup(session_id: str, exhibit_id: str, conn=Depends(get_db)) -> dict:
    exhibit = get_exhibit(exhibit_id)
    if exhibit is None:
        raise HTTPException(status_code=404,
                            detail={"code": "exhibit_not_found", "exhibit_id": exhibit_id})
    tracks_payload = [
        build_makeup_payload(conn, session_id, track) for track in exhibit.tracks
    ]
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
