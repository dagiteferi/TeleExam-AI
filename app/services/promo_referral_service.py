from __future__ import annotations

from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app.models.promo_referral import PromoReferral, _generate_code
from app.models.user import User
from app.schemas.promo_referral import (
    PromoReferralCreate,
    PromoReferralPublic,
    PromoReferralResponse,
    PromoReferralUpdate,
)

BOT_USERNAME = "TeleExamAI_bot"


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


def _to_response(row) -> PromoReferralResponse:
    return PromoReferralResponse(
        id=row.id,
        user_id=row.user_id,
        referrer_name=_display_name(row.first_name, row.last_name),
        referrer_username=row.telegram_username,
        referrer_telegram_id=row.telegram_id,
        code=row.code,
        bot_link=f"https://t.me/{BOT_USERNAME}?start=promo_{row.code}",
        welcome_message=row.welcome_message,
        is_active=row.is_active,
        click_count=row.click_count,
        created_at=row.created_at.isoformat() if row.created_at else None,
        updated_at=row.updated_at.isoformat() if row.updated_at else None,
    )


class PromoReferralService:

    @staticmethod
    async def list_all(conn: AsyncConnection) -> list[PromoReferralResponse]:
        result = await conn.execute(_joined_select().order_by(PromoReferral.created_at.desc()))
        return [_to_response(row) for row in result]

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
            is_active=row.is_active,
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
