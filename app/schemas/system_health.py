from __future__ import annotations

import datetime
from typing import Literal

from pydantic import BaseModel

# ok: fine · warning: needs attention soon · critical: down or about to hit a limit
# unknown: could not be checked (e.g. an API key is not configured)
HealthStatus = Literal["ok", "warning", "critical", "unknown"]


class UsageMeter(BaseModel):
    label: str
    used: float
    limit: float | None = None
    unit: str = ""
    note: str | None = None


class Detail(BaseModel):
    label: str
    value: str


class ServiceHealth(BaseModel):
    key: str
    name: str
    provider: str
    status: HealthStatus
    summary: str
    latency_ms: int | None = None
    usage: list[UsageMeter] = []
    details: list[Detail] = []
    hint: str | None = None


class SystemHealthResponse(BaseModel):
    checked_at: datetime.datetime
    overall: HealthStatus
    services: list[ServiceHealth]
