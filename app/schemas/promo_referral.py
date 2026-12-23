from __future__ import annotations

from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.promo_referral import DEFAULT_OFFER_PRICE_BIRR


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
    offer_price_birr: Optional[int] = Field(
        default=DEFAULT_OFFER_PRICE_BIRR, gt=0,
        description="New users who join via this link get PRO + Most Repeated for this price. null = no offer",
    )


class PromoReferralUpdate(BaseModel):
    """Admin updates a promo link's settings."""
    welcome_message: Optional[str] = None
    is_active: Optional[bool] = None
    # Send null to remove the offer and keep only the welcome message
    offer_price_birr: Optional[int] = Field(default=None, gt=0)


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
    offer_price_birr: Optional[int] = None
    is_active: bool
    click_count: int
    # New users who joined through this link, and how many of them paid the offer
    joined_count: int = 0
    paid_count: int = 0
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class PromoReferralPublic(BaseModel):
    """Returned to the bot when a new user starts via a promo link."""
    referrer_name: str
    referrer_username: Optional[str] = None
    welcome_message: str
    ref_code: str  # The referrer's invite_code, so normal referral credit works
    offer_price_birr: Optional[int] = None
    is_active: bool
