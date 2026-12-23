from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app.models.payment_request import PaymentRequest
from app.models.promo_referral import PromoReferral, _generate_code
from app.models.user import User
from app.schemas.promo_referral import (
    PromoReferralCreate,
    PromoReferralPublic,
    PromoReferralResponse,
    PromoReferralUpdate,
)

BOT_USERNAME = "TeleExamAI_bot"
OFFER_KIND = "promo_offer"  # payment_requests.kind: the promo price buys PRO + Most Repeated


def _display_name(first_name: str | None, last_name: str | None) -> str:
    parts = [p for p in (first_name, last_name) if p]
    return " ".join(parts) or "User"


def _joined_select():
    """Columns only. This app uses a Core connection, so ORM entities are not in the row."""
    return select(
        PromoReferral.id,
        PromoReferral.user_id,
        PromoReferral.code,
        PromoReferral.welcome_message,
        PromoReferral.offer_price_birr,
        PromoReferral.is_active,
        PromoReferral.click_count,
        PromoReferral.created_at,
        PromoReferral.updated_at,
        User.first_name,
        User.last_name,
        User.telegram_username,
        User.telegram_id,
        User.invite_code,
    ).join(User, PromoReferral.user_id == User.id)


def _to_response(row, joined_count: int = 0, paid_count: int = 0) -> PromoReferralResponse:
    return PromoReferralResponse(
        id=row.id,
        user_id=row.user_id,
        referrer_name=_display_name(row.first_name, row.last_name),
        referrer_username=row.telegram_username,
        referrer_telegram_id=row.telegram_id,
        code=row.code,
        bot_link=f"https://t.me/{BOT_USERNAME}?start=promo_{row.code}",
        welcome_message=row.welcome_message,
        offer_price_birr=row.offer_price_birr,
        is_active=row.is_active,
        click_count=row.click_count,
        joined_count=joined_count,
        paid_count=paid_count,
        created_at=row.created_at.isoformat() if row.created_at else None,
        updated_at=row.updated_at.isoformat() if row.updated_at else None,
    )


class PromoReferralService:

    @staticmethod
    async def list_all(conn: AsyncConnection) -> list[PromoReferralResponse]:
        result = await conn.execute(_joined_select().order_by(PromoReferral.created_at.desc()))
        rows = result.all()
        joined = dict((await conn.execute(
            select(User.promo_referral_id, func.count())
            .where(User.promo_referral_id.is_not(None))
            .group_by(User.promo_referral_id)
        )).all())
        paid = dict((await conn.execute(
            select(User.promo_referral_id, func.count(func.distinct(User.id)))
            .join(PaymentRequest, PaymentRequest.user_id == User.id)
            .where(User.promo_referral_id.is_not(None),
                   PaymentRequest.kind == OFFER_KIND, PaymentRequest.status == "approved")
            .group_by(User.promo_referral_id)
        )).all())
        return [_to_response(row, joined.get(row.id, 0), paid.get(row.id, 0)) for row in rows]

    @staticmethod
    async def create(conn: AsyncConnection, body: PromoReferralCreate) -> PromoReferralResponse:
        # Verify user exists
        user_result = await conn.execute(select(User.id).where(User.id == body.user_id))
        if user_result.scalar_one_or_none() is None:
            raise ValueError("User not found")

        # Check if a promo already exists for this user
        existing = await conn.execute(
            select(PromoReferral.id).where(
                PromoReferral.user_id == body.user_id,
                PromoReferral.is_active == True,
            )
        )
        if existing.scalar_one_or_none():
            raise ValueError("An active promo link already exists for this user")

        from sqlalchemy.dialects.postgresql import insert as pg_insert
        import datetime

        now = datetime.datetime.now(datetime.timezone.utc)
        stmt = (
            pg_insert(PromoReferral)
            .values(
                user_id=body.user_id,
                code=_generate_code(),
                welcome_message=body.welcome_message,
                offer_price_birr=body.offer_price_birr,
                created_at=now,
                updated_at=now,
            )
            .returning(PromoReferral.id)
        )
        result = await conn.execute(stmt)
        await conn.commit()
        new_id = result.scalar_one()

        # Re-query with join to get both PromoReferral and User
        result2 = await conn.execute(_joined_select().where(PromoReferral.id == new_id))
        return _to_response(result2.one())

    @staticmethod
    async def update(conn: AsyncConnection, promo_id: UUID, body: PromoReferralUpdate) -> PromoReferralResponse:
        import datetime

        update_data = body.model_dump(exclude_unset=True)
        if not update_data:
            raise ValueError("No fields to update")

        update_data["updated_at"] = datetime.datetime.now(datetime.timezone.utc)
        await conn.execute(
            update(PromoReferral)
            .where(PromoReferral.id == promo_id)
            .values(**update_data)
        )
        await conn.commit()

        result = await conn.execute(_joined_select().where(PromoReferral.id == promo_id))
        row = result.one_or_none()
        if not row:
            raise ValueError("Promo referral not found")
        return _to_response(row)

    @staticmethod
    async def delete(conn: AsyncConnection, promo_id: UUID) -> None:
        from sqlalchemy import delete as sql_delete
        result = await conn.execute(
            sql_delete(PromoReferral).where(PromoReferral.id == promo_id)
        )
        await conn.commit()
        if result.rowcount == 0:
            raise ValueError("Promo referral not found")

    @staticmethod
    async def get_by_code(conn: AsyncConnection, code: str) -> PromoReferralPublic | None:
        """Used by the bot to fetch promo info when a user starts via a promo link."""
        result = await conn.execute(_joined_select().where(PromoReferral.code == code))
        row = result.one_or_none()
        if not row:
            return None

        return PromoReferralPublic(
            referrer_name=_display_name(row.first_name, row.last_name),
            referrer_username=row.telegram_username,
            welcome_message=row.welcome_message,
            ref_code=str(row.invite_code),
            offer_price_birr=row.offer_price_birr,
            is_active=row.is_active,
        )

    @staticmethod
    async def attach_new_user(conn: AsyncConnection, user_id: UUID, code: str) -> None:
        """Records the promo link a new user joined through, so they can buy its offer.
        The link's own owner never gets their own offer. Does not commit."""
        promo = (await conn.execute(
            select(PromoReferral.id, PromoReferral.user_id)
            .where(PromoReferral.code == code, PromoReferral.is_active == True)
        )).one_or_none()
        if not promo or promo.user_id == user_id:
            return
        await conn.execute(
            update(User)
            .where(User.id == user_id, User.promo_referral_id.is_(None))
            .values(promo_referral_id=promo.id)
        )

    @staticmethod
    async def offer_price_for(conn: AsyncConnection, user) -> int | None:
        """The price this user may pay for PRO + Most Repeated now, or None.
        `user` needs promo_referral_id, is_pro and is_full_access."""
        get = user.get if isinstance(user, Mapping) else (lambda key: getattr(user, key, None))
        promo_id = get("promo_referral_id")
        if not promo_id or get("is_pro") or get("is_full_access"):
            return None
        return await conn.scalar(
            select(PromoReferral.offer_price_birr)
            .where(PromoReferral.id == promo_id, PromoReferral.is_active == True)
        )

    @staticmethod
    async def increment_click(conn: AsyncConnection, code: str) -> None:
        """Bump click count when a new user starts the bot via this promo link."""
        await conn.execute(
            update(PromoReferral)
            .where(PromoReferral.code == code)
            .values(click_count=PromoReferral.click_count + 1)
        )
        await conn.commit()
