from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api.deps import get_db_conn
from app.schemas.promo_referral import PromoReferralPublic
from app.services.promo_referral_service import PromoReferralService

router = APIRouter(prefix="/promo-referral")


@router.get("/{code}", response_model=PromoReferralPublic)
async def get_promo_referral_by_code(
    code: str,
    count: bool = Query(True),
    conn: AsyncConnection = Depends(get_db_conn),
) -> PromoReferralPublic:
    """
    Bot-facing endpoint: returns the promo referral info for a given code.
    Increments the click count and returns the referrer's name + welcome message.
    Pass count=false when only resolving the referrer, so a click is recorded once.
    """
    promo = await PromoReferralService.get_by_code(conn, code)
    if not promo:
        raise HTTPException(status_code=404, detail="Promo link not found")
    if not promo.is_active:
        raise HTTPException(status_code=410, detail="Promo link is no longer active")

    if count:
        await PromoReferralService.increment_click(conn, code)

    return promo
