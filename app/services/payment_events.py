from __future__ import annotations

import datetime
import uuid

import structlog
from sqlalchemy import insert, select, func
from sqlalchemy.ext.asyncio import AsyncConnection

from app.models.payment_request_event import PaymentRequestEvent

logger = structlog.get_logger(__name__)


async def log_payment_event(
    conn: AsyncConnection,
    *,
    user_id,
    action: str,
    kind: str = "pro",
    request_id=None,
    actor: str = "user",
    detail: str | None = None,
) -> None:
    """
    Records one payment action for the admin history. Runs in a savepoint and never
    raises: a failed audit write must not block or roll back the payment itself.
    The caller commits.
    """
    try:
        async with conn.begin_nested():
            await conn.execute(
                insert(PaymentRequestEvent).values(
                    id=uuid.uuid4(),
                    request_id=request_id,
                    user_id=user_id,
                    action=action,
                    kind=kind or "pro",
                    actor=actor,
                    detail=detail,
                    created_at=datetime.datetime.now(datetime.timezone.utc),
                )
            )
    except Exception as e:
        logger.warning("Failed to log payment event", action=action, error=str(e))


async def recently_logged(conn: AsyncConnection, *, user_id, action: str, request_id, minutes: int = 10) -> bool:
    """True if the same action was logged for this request in the last `minutes` (stops log spam)."""
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes)
    try:
        async with conn.begin_nested():
            count = await conn.scalar(
                select(func.count())
                .select_from(PaymentRequestEvent)
                .where(
                    PaymentRequestEvent.user_id == user_id,
                    PaymentRequestEvent.action == action,
                    PaymentRequestEvent.request_id == request_id,
                    PaymentRequestEvent.created_at >= since,
                )
            )
        return bool(count)
    except Exception:
        return False
