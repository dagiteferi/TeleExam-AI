from __future__ import annotations

import datetime
import secrets
import uuid

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.db.postgres import Base


def _generate_code() -> str:
    """Generate a short, URL-safe promo code like 'X7kQ9m'."""
    return secrets.token_urlsafe(6)[:8]


DEFAULT_OFFER_PRICE_BIRR = 500


class PromoReferral(Base):
    __tablename__ = "promo_referrals"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    code = Column(String(32), unique=True, nullable=False, default=_generate_code)
    welcome_message = Column(
        Text,
        nullable=False,
        default=(
            "You'll get a special offer! Start exploring and make your "
            "Exit Exam preparation more effective with TeleExamAI!"
        ),
    )
    # The link's offer: this price buys PRO + Most Repeated together. NULL = a welcome message only.
    offer_price_birr = Column(Integer, nullable=True, default=DEFAULT_OFFER_PRICE_BIRR, server_default="500")
    is_active = Column(Boolean, nullable=False, default=True)
    click_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.datetime.now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=datetime.datetime.now, onupdate=datetime.datetime.now)

    # Relationship to the user (the influencer / referrer)
    user = relationship("User", foreign_keys=[user_id])
