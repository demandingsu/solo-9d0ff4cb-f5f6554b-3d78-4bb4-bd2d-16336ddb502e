"""HTTP 请求/响应模型（仅约束入参形状；越界/版号等业务校验在路由层）。"""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator


class IntervalIn(BaseModel):
    start_ms: int = Field(description="区间起点（含），毫秒，>= 0")
    end_ms: int = Field(description="区间终点（不含），毫秒，须 > start_ms")

    @model_validator(mode="after")
    def _check_order(self) -> "IntervalIn":
        if self.end_ms <= self.start_ms:
            raise ValueError("end_ms must be strictly greater than start_ms")
        if self.start_ms < 0:
            raise ValueError("start_ms must be >= 0")
        return self


class ReportRequest(BaseModel):
    """进度上报。

    两种写法等价：
    - 单区间简写：``{"session_id": ..., "track_id": ..., "start_ms": 0, "end_ms": 10000}``
    - 批量：``{"session_id": ..., "track_id": ..., "intervals": [...]}``

    ``version`` 是设备播放时使用的剪辑表版号，缺省解释为**初版 1**。
    区间按该版该轨的时间轴校验（见路由层）；批量上报为原子操作：任一分钟
    区间越界/非法或版号不存在，整批退回，已存进度不变。
    """

    session_id: str = Field(min_length=1, max_length=64, description="会话 ID")
    track_id: str = Field(min_length=1, max_length=128, description="音轨 ID")
    version: int | None = Field(
        default=None,
        ge=1,
        description="设备播放的剪辑表版号；缺省/未带时按初版 1 解释",
    )
    intervals: list[IntervalIn] | None = Field(
        default=None, description="毫秒区间列表，允许乱序与重叠"
    )
    start_ms: int | None = Field(default=None, description="单区间简写起点")
    end_ms: int | None = Field(default=None, description="单区间简写终点")
    label: str | None = Field(default=None, max_length=128, description="可选会话标签")

    @model_validator(mode="after")
    def _normalize(self) -> "ReportRequest":
        if self.intervals is None:
            if self.start_ms is None or self.end_ms is None:
                raise ValueError(
                    "provide either 'intervals' or both 'start_ms' and 'end_ms'"
                )
            self.intervals = [
                IntervalIn(start_ms=self.start_ms, end_ms=self.end_ms)
            ]
        if not self.intervals:
            raise ValueError("intervals must not be empty")
        return self


class ReplacementIn(BaseModel):
    segment_no: int = Field(ge=1, description="被换录的段号（该轨从 1 开始）")
    duration_ms: int = Field(ge=1, description="该段新时长（毫秒，正整数）")
    point_nos: list[int] = Field(
        min_length=1, description="该段新要点编号，须属于本展品的要点"
    )


class PublishRequest(BaseModel):
    """发布新版剪辑表（换录一段导览）。

    - ``expected_version``：请求方看到的**当前版号**，用于乐观锁；与库中
      现行版不一致即视为「发布请求过期」，整次退回。
    - ``replacements``：本次换录的段号及其新时长/要点，至少一段。
      未列出的段视为**沿用**，其旧版已播部分被搬到新版对应位置；
      列出的段即使时长/要点与旧版相同也从零计。
    """

    expected_version: int = Field(ge=1, description="请求方看到的当前版号（乐观锁）")
    replacements: list[ReplacementIn] | None = Field(
        default=None, description="换录段列表；未列出的段沿用"
    )
    segment_no: int | None = Field(
        default=None, ge=1, description="单段换录简写：替换段号"
    )
    duration_ms: int | None = Field(
        default=None, ge=1, description="单段换录简写：新时长（毫秒）"
    )
    point_nos: list[int] | None = Field(
        default=None, description="单段换录简写：新要点编号"
    )

    @model_validator(mode="after")
    def _normalize(self) -> "PublishRequest":
        if self.replacements is None:
            if (
                self.segment_no is None
                or self.duration_ms is None
                or self.point_nos is None
            ):
                raise ValueError(
                    "provide either 'replacements' or "
                    "'segment_no' + 'duration_ms' + 'point_nos'"
                )
            self.replacements = [
                ReplacementIn(
                    segment_no=self.segment_no,
                    duration_ms=self.duration_ms,
                    point_nos=self.point_nos,
                )
            ]
        if not self.replacements:
            raise ValueError("replacements must not be empty")
        return self


class SessionCreate(BaseModel):
    id: str | None = Field(
        default=None, max_length=64, description="自定义会话 ID；缺省自动生成"
    )
    label: str = Field(default="", max_length=128)
