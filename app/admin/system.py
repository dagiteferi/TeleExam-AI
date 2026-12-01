from __future__ import annotations

import datetime

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncConnection

from app.admin.deps import get_admin_db, require_superadmin
from app.schemas.system_health import SystemHealthResponse
from app.services.system_health import collect, worst

router = APIRouter(prefix="/system", dependencies=[Depends(require_superadmin)])


@router.get("/health", response_model=SystemHealthResponse)
async def system_health(conn: AsyncConnection = Depends(get_admin_db)) -> SystemHealthResponse:
    """Every service's status and free-plan usage, for the admin System Health page."""
    services = await collect(conn)
    return SystemHealthResponse(
        checked_at=datetime.datetime.now(datetime.timezone.utc),
        overall=worst(*(s.status for s in services)),
        services=services,
    )
