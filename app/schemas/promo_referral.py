from __future__ import annotations

from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class PromoReferralCreate(BaseModel):
    """Admin creates a promo link for a specific user."""
    user_id: UUID = Field(..., description="The user (influencer) to create the promo link for")
    welcome_message: str = Field(
        default=(
            "You'll get a special offer! Start exploring and make your "
            "Exit Exam preparation more effective with TeleExamAI!"
        ),
        description="Custom welcome message shown to users who join via this link",
    )


class PromoReferralUpdate(BaseModel):
    """Admin updates a promo link's settings."""
    welcome_message: Optional[str] = None
    is_active: Optional[bool] = None


class PromoReferralResponse(BaseModel):
    """Returned to admin panel."""
    id: UUID
    user_id: UUID
    referrer_name: str = ""
    referrer_username: Optional[str] = None
    referrer_telegram_id: Optional[int] = None
    code: str
    bot_link: str = ""
    welcome_message: str
    is_active: bool
    click_count: int
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class PromoReferralPublic(BaseModel):
    """Returned to the bot when a new user starts via a promo link."""
    referrer_name: str
    referrer_username: Optional[str] = None
    welcome_message: str
    ref_code: str  # The referrer's invite_code, so normal referral credit works
    is_active: bool
