"""HTTP 请求/响应模型（仅约束入参形状；越界的业务校验在路由层）。"""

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

    批量上报为原子操作：任一分钟区间越界/非法则整批退回，已存进度不变。
    """

    session_id: str = Field(min_length=1, max_length=64, description="会话 ID")
    track_id: str = Field(min_length=1, max_length=128, description="音轨 ID")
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


class SessionCreate(BaseModel):
    id: str | None = Field(
        default=None, max_length=64, description="自定义会话 ID；缺省自动生成"
    )
    label: str = Field(default="", max_length=128)
