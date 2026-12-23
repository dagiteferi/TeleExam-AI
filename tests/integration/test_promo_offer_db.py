"""Promo offer (PRO + Most Repeated for the link's price) against a real, throwaway Postgres.

    MOST_REPEATED_TEST_DB=postgresql+asyncpg://postgres:test@127.0.0.1:55432/exit_test pytest tests/integration

The database must be migrated to head. The services commit, so rows stay behind: use a throwaway
database. Every test makes its own users and links, so runs never collide.
"""
import os
import random
import uuid
from urllib.parse import urlparse

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import create_async_engine

from app.admin import payments as admin_payments
from app.api.payments import _eligibility_error
from app.api.user import build_user_response
from app.models.payment_request import PaymentRequest
from app.models.user import User
from app.schemas.most_repeated import MostRepeatedRules
from app.schemas.promo_referral import PromoReferralCreate, PromoReferralUpdate
from app.schemas.users import UserUpsertRequest
from app.services.promo_referral_service import OFFER_KIND, PromoReferralService
from app.services.user_service import UserService

DB_URL = os.environ.get("MOST_REPEATED_TEST_DB")
pytestmark = [
    pytest.mark.skipif(not DB_URL, reason="set MOST_REPEATED_TEST_DB to a local test database"),
    pytest.mark.asyncio(loop_scope="module"),
]
if DB_URL and urlparse(DB_URL).hostname not in ("127.0.0.1", "localhost"):
    raise RuntimeError("These tests only run against a local database")

RULES = MostRepeatedRules(free_courses=2, pro_courses=5, free_per_course=3, pro_per_course=10, addon_price_birr=150)
ADMIN = {"email": "admin@test"}


@pytest_asyncio.fixture(loop_scope="module")
async def conn():
    engine = create_async_engine(DB_URL)
    async with engine.connect() as c:
        yield c
    await engine.dispose()


def _tg_id() -> int:
    return random.randint(10**9, 10**12)


async def _user(conn, **values) -> uuid.UUID:
    user_id = uuid.uuid4()
    await conn.execute(insert(User).values(id=user_id, telegram_id=_tg_id(), first_name="Mark", **values))
    await conn.commit()
    return user_id


async def _promo(conn, **body):
    owner = await _user(conn)
    return await PromoReferralService.create(conn, PromoReferralCreate(user_id=owner, **body))


async def _join(conn, code: str, telegram_id: int | None = None):
    telegram_id = telegram_id or _tg_id()
    return await UserService().upsert_user(
        conn, telegram_id=telegram_id, user_data=UserUpsertRequest(telegram_id=telegram_id, promo_code=code),
    )


async def _row(conn, user_id):
    return (await conn.execute(select(User).where(User.id == user_id))).mappings().one()


async def test_a_new_user_from_the_link_is_offered_pro_and_most_repeated_for_its_price(conn):
    promo = await _promo(conn)
    assert promo.offer_price_birr == 500

    user = await _join(conn, promo.code)
    profile = await build_user_response(conn, user)

    assert profile.promo_offer_price_birr == 500
    assert _eligibility_error(await _row(conn, user.id), OFFER_KIND, RULES, 500) is None


async def test_the_admin_sets_the_price_per_link(conn):
    promo = await _promo(conn, offer_price_birr=350)
    user = await _join(conn, promo.code)
    assert (await build_user_response(conn, user)).promo_offer_price_birr == 350

    await PromoReferralService.update(conn, promo.id, PromoReferralUpdate(offer_price_birr=450))
    assert (await build_user_response(conn, user)).promo_offer_price_birr == 450


async def test_a_link_without_a_price_or_switched_off_offers_nothing(conn):
    no_price = await _promo(conn, offer_price_birr=None)
    user = await _join(conn, no_price.code)
    assert (await build_user_response(conn, user)).promo_offer_price_birr is None
    assert _eligibility_error(await _row(conn, user.id), OFFER_KIND, RULES, None) is not None

    promo = await _promo(conn)
    other = await _join(conn, promo.code)
    await PromoReferralService.update(conn, promo.id, PromoReferralUpdate(is_active=False))
    assert (await build_user_response(conn, other)).promo_offer_price_birr is None


async def test_an_existing_student_opening_the_link_does_not_get_the_offer(conn):
    from app.models.department import Department
    dept = uuid.uuid4()
    await conn.execute(insert(Department).values(id=dept, code=f"d-{dept}", name="Dept"))
    telegram_id = _tg_id()
    await conn.execute(insert(User).values(id=uuid.uuid4(), telegram_id=telegram_id, department_id=dept))
    await conn.commit()
    promo = await _promo(conn)

    user = await _join(conn, promo.code, telegram_id)

    assert user.promo_referral_id is None
    assert (await build_user_response(conn, user)).promo_offer_price_birr is None


async def test_the_links_owner_never_gets_their_own_offer(conn):
    promo = await _promo(conn)
    owner_tg = (await _row(conn, promo.user_id))["telegram_id"]
    user = await _join(conn, promo.code, owner_tg)
    assert user.promo_referral_id is None


async def test_a_second_link_does_not_replace_the_first(conn):
    first, second = await _promo(conn, offer_price_birr=500), await _promo(conn, offer_price_birr=100)
    telegram_id = _tg_id()
    await _join(conn, first.code, telegram_id)
    user = await _join(conn, second.code, telegram_id)
    assert (await build_user_response(conn, user)).promo_offer_price_birr == 500


async def test_approving_the_offer_gives_pro_and_most_repeated_and_counts_on_the_link(conn, monkeypatch):
    sent = []

    async def fake_send(telegram_id, text, **kw):
        sent.append(text)
    monkeypatch.setattr(admin_payments, "send_telegram_message", fake_send)

    promo = await _promo(conn, offer_price_birr=500)
    user = await _join(conn, promo.code)
    request_id = uuid.uuid4()
    await conn.execute(insert(PaymentRequest).values(
        id=request_id, user_id=user.id, screenshot_url="x", status="pending", kind=OFFER_KIND, amount_birr=500,
    ))
    await conn.commit()

    response = await admin_payments.approve_payment_request(request_id, ADMIN, conn)

    row = await _row(conn, user.id)
    assert row["is_pro"] and row["most_repeated_unlocked"]
    assert response.amount_birr == 500 and response.kind == OFFER_KIND
    assert "PRO" in sent[0] and "Most Repeated" in sent[0]
    profile = await build_user_response(conn, await UserService().get_user_by_telegram_id(conn, user.telegram_id))
    assert profile.most_repeated_unlocked and profile.promo_offer_price_birr is None  # bought: no more offer

    listed = {p.id: p for p in await PromoReferralService.list_all(conn)}[promo.id]
    assert (listed.joined_count, listed.paid_count) == (1, 1)


async def test_a_pro_user_cannot_buy_or_be_approved_for_the_offer_again(conn, monkeypatch):
    async def fake_send(*a, **kw):
        pass
    monkeypatch.setattr(admin_payments, "send_telegram_message", fake_send)

    promo = await _promo(conn)
    user = await _join(conn, promo.code)
    from sqlalchemy import update
    await conn.execute(update(User).where(User.id == user.id).values(is_pro=True))
    request_id = uuid.uuid4()
    await conn.execute(insert(PaymentRequest).values(
        id=request_id, user_id=user.id, screenshot_url="x", status="pending", kind=OFFER_KIND, amount_birr=500,
    ))
    await conn.commit()

    assert _eligibility_error(await _row(conn, user.id), OFFER_KIND, RULES, 500) == "You are already PRO."
    with pytest.raises(HTTPException) as refused:
        await admin_payments.approve_payment_request(request_id, ADMIN, conn)
    assert refused.value.status_code == 400
