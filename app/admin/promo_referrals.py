from __future__ import annotations

import html
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncConnection

from app.admin.deps import require_superadmin, get_admin_db
from app.core.notify import send_telegram_message
from app.schemas.promo_referral import (
    PromoReferralCreate,
    PromoReferralResponse,
    PromoReferralUpdate,
)
from app.services.promo_referral_service import PromoReferralService

router = APIRouter(prefix="/promo-referrals")


@router.get(
    "",
    response_model=list[PromoReferralResponse],
    dependencies=[Depends(require_superadmin)],
)
async def list_promo_referrals(
    conn: AsyncConnection = Depends(get_admin_db),
) -> list[PromoReferralResponse]:
    """List all promo referral links with referrer info."""
    return await PromoReferralService.list_all(conn)


@router.post(
    "",
    response_model=PromoReferralResponse,
    dependencies=[Depends(require_superadmin)],
)
async def create_promo_referral(
    body: PromoReferralCreate,
    conn: AsyncConnection = Depends(get_admin_db),
) -> PromoReferralResponse:
    """Create a promo referral link for a specific user."""
    try:
        created = await PromoReferralService.create(conn, body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if created.referrer_telegram_id:
        if created.referrer_username:
            hello = f"@{html.escape(created.referrer_username)}"
        else:
            hello = html.escape(created.referrer_name or "there")
        link = created.bot_link
        offer_line = (
            f"💎 New students who join through your link get <b>PRO + Most Repeated for "
            f"{created.offer_price_birr} Birr</b>.\n\n"
            if created.offer_price_birr else ""
        )
        await send_telegram_message(
            created.referrer_telegram_id,
            "🎉 <b>Your Special Referral Link Is Ready!</b>\n"
            f"Hello, {hello}!\n\n"
            "We have created a special referral campaign for you on TeleExamAI.\n\n"
            "🎁 <b>Your Special Offer Campaign</b>\n\n"
            "Share your personal referral link with friends, classmates, and student communities.\n\n"
            "Anyone who joins TeleExamAI through your link will receive a special welcome message "
            "and information about your exclusive offer.\n\n"
            f"{offer_line}"
            "🔗 <b>Your Referral Link:</b>\n"
            f"{html.escape(link)}\n\n"
            "📊 You can track the students who join through your referral campaign.\n\n"
            "Thank you for helping more students prepare for their Exit Exams! ❤️",
        )
    return created


@router.put(
    "/{promo_id}",
    response_model=PromoReferralResponse,
    dependencies=[Depends(require_superadmin)],
)
async def update_promo_referral(
    promo_id: UUID,
    body: PromoReferralUpdate,
    conn: AsyncConnection = Depends(get_admin_db),
) -> PromoReferralResponse:
    """Update a promo referral link's welcome message or active status."""
    try:
        return await PromoReferralService.update(conn, promo_id, body)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.delete(
    "/{promo_id}",
    dependencies=[Depends(require_superadmin)],
)
async def delete_promo_referral(
    promo_id: UUID,
    conn: AsyncConnection = Depends(get_admin_db),
):
    """Delete a promo referral link."""
    try:
        await PromoReferralService.delete(conn, promo_id)
        return {"message": "Promo referral deleted"}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
