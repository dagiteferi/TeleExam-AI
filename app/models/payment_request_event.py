from __future__ import annotations

import datetime
import uuid

from sqlalchemy import Column, DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import UUID

from app.db.postgres import Base


class PaymentRequestEvent(Base):
    """
    Audit trail of everything that happens to payments, shown to admins:
    submitted, cancelled by the user, blocked re-uploads, rate limits, approve and reject.
    """

    __tablename__ = "payment_request_events"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Kept (as NULL) when an admin deletes the request, so the history survives
    request_id = Column(UUID(as_uuid=True), ForeignKey("payment_requests.id", ondelete="SET NULL"), nullable=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    # submitted, cancelled, blocked_pending, blocked_limit, blocked_file, approved, rejected
    action = Column(String(50), nullable=False)
    kind = Column(String(50), nullable=False, default="pro")
    actor = Column(String(255), nullable=False, default="user")  # "user" or "admin:<email>"
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.datetime.now)
