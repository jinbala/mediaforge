"""Amazon 美国站定期采样的请求与历史记录。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class MonitorRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    source: str = Field(min_length=1, max_length=2048)
    keyword: str = Field(default="", max_length=100)


class MonitorStateUpdate(BaseModel):
    enabled: bool


class MonitorThresholds(BaseModel):
    price_percent: float | None = Field(default=None, gt=0, le=1000)
    bsr_positions: int | None = Field(default=None, gt=0, le=10000000)
    search_positions: int | None = Field(default=None, gt=0, le=10000)
    stale_hours: int = Field(default=72, ge=24, le=720)


class MonitorTarget(BaseModel):
    id: UUID
    asin: str
    keyword: str
    source_url: str
    site: Literal["US"] = "US"
    enabled: bool
    next_at: datetime
    thresholds: MonitorThresholds = Field(default_factory=MonitorThresholds)


class MonitorRank(BaseModel):
    category_key: str
    category: str
    rank: int = Field(gt=0)


class MonitorObservation(BaseModel):
    status: Literal["observed", "partial", "failed"]
    source_url: str
    observed_at: datetime
    issue: str | None = None
    issue_code: str | None = None
    price: float | None = None
    currency: str | None = None
    list_price: float | None = None
    featured_price: float | None = None
    promotion: str | None = None
    rating_count: int | None = None
    first_available: str | None = None
    bsr: list[MonitorRank] = Field(default_factory=list)
    search_rank: int | None = None
    search_sample_count: int | None = None
    sponsored: bool | None = None


class MonitorAlert(BaseModel):
    metric: Literal["price", "bsr", "search"]
    label: str
    previous: float
    current: float
    change: float
    threshold: float
    baseline_at: datetime


class MonitorSample(MonitorObservation):
    scheduled_at: datetime
    alerts: list[MonitorAlert] = Field(default_factory=list)


class MonitorHistory(BaseModel):
    target: MonitorTarget
    samples: list[MonitorSample]
    last_observed_at: datetime | None = None
    stale: bool = False
