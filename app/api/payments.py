from __future__ import annotations
import asyncio
import uuid as _uuid
import datetime
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile, File
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy import select, func, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.deps import telegram_id_header, get_db_conn
from app.models.bank_account import BankAccount
from app.models.payment_request import PaymentRequest
from app.models.user import User
from app.schemas.payment import (
    BankAccountResponse,
    PaymentCheckRequest,
    PaymentCheckResponse,
    PaymentRequestResponse,
)
from app.core.config import settings
from app.schemas.most_repeated import MostRepeatedRules
from app.services import most_repeated_service as most_repeated
from app.services.promo_referral_service import OFFER_KIND, PromoReferralService
from app.db.supabase import get_supabase
from app.services.payment_events import log_payment_event, recently_logged

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/payments")

RECEIPTS_BUCKET = "payment-receipts"
VALID_PAYMENT_KINDS = {"pro", "dual_department", most_repeated.ADDON_KIND, OFFER_KIND}


@router.get("/banks", response_model=list[BankAccountResponse])
async def get_active_banks(
    conn: AsyncConnection = Depends(get_db_conn),
    telegram_id: str = Depends(telegram_id_header),
) -> list[BankAccountResponse]:
    """Returns a list of all active bank accounts for the user to make a payment to."""
    query = select(BankAccount).where(BankAccount.is_active == True)
    result = await conn.execute(query)
    banks = result.mappings().all()
    return [BankAccountResponse(**b) for b in banks]


# ── Helpers ──────────────────────────────────────────────────────────────────

def _parse_tg_id(telegram_id: str | None) -> int:
    try:
        return int(telegram_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid Telegram ID")


def _normalize_kind(kind: str | None) -> str:
    kind = (kind or "pro").strip().lower()
    if kind not in VALID_PAYMENT_KINDS:
        raise HTTPException(status_code=400, detail="Invalid payment kind")
    return kind


async def _get_user(conn: AsyncConnection, tg_id: int):
    user = (await conn.execute(select(User).where(User.telegram_id == tg_id))).mappings().one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


def _eligibility_error(user, kind: str, rules: MostRepeatedRules, offer_price: int | None = None) -> str | None:
    """Why this user cannot pay for `kind` right now, or None if they can."""
    if kind == OFFER_KIND:
        if user["is_pro"] or user.get("is_full_access"):
            return "You are already PRO."
        if offer_price is None:
            return "This special offer is not available for your account."
        return None
    if kind == "pro":
        if user["is_pro"]:
            return "You are already PRO."
        return None
    if kind == most_repeated.ADDON_KIND:
        if not rules.enabled:
            return "Most Repeated is not available right now."
        if user.get("is_full_access") or user.get("most_repeated_unlocked"):
            return "Every Most Repeated topic is already open for you."
        if not user["is_pro"]:
            return (
                f"Upgrade to PRO for {settings.PRO_PRICE_BIRR} Birr before paying "
                f"{rules.addon_price_birr} Birr to unlock every Most Repeated topic."
            )
        return None
    if not user["is_pro"] and not user.get("is_full_access"):
        return (
            f"Upgrade to PRO for {settings.PRO_PRICE_BIRR} Birr before paying "
            f"{settings.DUAL_DEPT_PRICE_BIRR} Birr to unlock a second department."
        )
    if not user.get("secondary_department_id"):
        return "Choose a second department before submitting the dual payment."
    if user.get("secondary_department_unlocked"):
        return "Your second department is already unlocked."
    return None


async def _pending_request(conn: AsyncConnection, user_id, kind: str):
    """The user's newest pending request of this kind, if any."""
    return (
        await conn.execute(
            select(PaymentRequest)
            .where(
                PaymentRequest.user_id == user_id,
                PaymentRequest.kind == kind,
                PaymentRequest.status == "pending",
            )
            .order_by(PaymentRequest.created_at.desc())
            .limit(1)
        )
    ).mappings().one_or_none()


async def _submissions_last_day(conn: AsyncConnection, user_id) -> int:
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)
    return await conn.scalar(
        select(func.count())
        .select_from(PaymentRequest)
        .where(PaymentRequest.user_id == user_id, PaymentRequest.created_at >= since)
    ) or 0


def _limit_message() -> str:
    return (
        f"You have reached the limit of {settings.PAYMENT_MAX_SUBMISSIONS_PER_DAY} receipt uploads "
        "in 24 hours. Please wait for the admin to review your receipt, or try again tomorrow."
    )


def _image_type(data: bytes) -> str | None:
    """Content type from the file's first bytes; None if it is not a JPEG, PNG or WEBP image."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


async def _lock_user_payments(conn: AsyncConnection, user_id) -> None:
    """Serializes payment writes per user until commit, so two uploads can't both pass the pending check."""
    await conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"payreq:{user_id}"})


# ── Endpoints ────────────────────────────────────────────────────────────────

@router.post("/check", response_model=PaymentCheckResponse)
async def check_can_upload(
    body: PaymentCheckRequest,
    conn: AsyncConnection = Depends(get_db_conn),
    telegram_id: str = Depends(telegram_id_header),
) -> PaymentCheckResponse:
    """
    Asked by the bot before it requests a receipt photo, so no image is uploaded when it
    would be refused anyway. A blocked re-upload is logged for the admins.
    """
    tg_id = _parse_tg_id(telegram_id)
    kind = _normalize_kind(body.kind)
    user = await _get_user(conn, tg_id)

    offer_price = await PromoReferralService.offer_price_for(conn, user)
    error = _eligibility_error(user, kind, await most_repeated.get_rules(conn), offer_price)
    if error:
        return PaymentCheckResponse(status="not_allowed", message=error)

    pending = await _pending_request(conn, user["id"], kind)
    if pending:
        # One log line per 10 minutes is enough to show the admin the user is waiting
        if not await recently_logged(conn, user_id=user["id"], action="blocked_pending", request_id=pending["id"]):
            await log_payment_event(
                conn, user_id=user["id"], action="blocked_pending", kind=kind, request_id=pending["id"],
                detail="Tried to upload another receipt while this one was pending",
            )
            await conn.commit()
        return PaymentCheckResponse(status="pending_exists", pending=PaymentRequestResponse(**pending))

    if await _submissions_last_day(conn, user["id"]) >= settings.PAYMENT_MAX_SUBMISSIONS_PER_DAY:
        await log_payment_event(conn, user_id=user["id"], action="blocked_limit", kind=kind, detail=_limit_message())
        await conn.commit()
        return PaymentCheckResponse(status="limit_reached", message=_limit_message())

    return PaymentCheckResponse(status="ok")


@router.get("/pending", response_model=list[PaymentRequestResponse])
async def get_my_pending_requests(
    conn: AsyncConnection = Depends(get_db_conn),
    telegram_id: str = Depends(telegram_id_header),
) -> list[PaymentRequestResponse]:
    """The user's pending payment requests (newest first). Read only."""
    user = await _get_user(conn, _parse_tg_id(telegram_id))
    rows = (
        await conn.execute(
            select(PaymentRequest)
            .where(PaymentRequest.user_id == user["id"], PaymentRequest.status == "pending")
            .order_by(PaymentRequest.created_at.desc())
        )
    ).mappings().all()
    return [PaymentRequestResponse(**r) for r in rows]


@router.post("/requests/{request_id}/cancel", response_model=PaymentRequestResponse)
async def cancel_my_payment_request(
    request_id: UUID,
    conn: AsyncConnection = Depends(get_db_conn),
    telegram_id: str = Depends(telegram_id_header),
) -> PaymentRequestResponse:
    """
    The user withdraws their own pending receipt (e.g. to send a corrected one).
    The row and image are kept with status "cancelled" so admins still see it.
    """
    user = await _get_user(conn, _parse_tg_id(telegram_id))
    await _lock_user_payments(conn, user["id"])

    pr = (
        await conn.execute(
            select(PaymentRequest).where(PaymentRequest.id == request_id, PaymentRequest.user_id == user["id"])
        )
    ).mappings().one_or_none()
    if not pr:
        raise HTTPException(status_code=404, detail="Payment request not found")
    if pr["status"] != "pending":
        raise HTTPException(status_code=400, detail=f"This payment is already {pr['status']} and cannot be cancelled")

    now = datetime.datetime.now(datetime.timezone.utc)
    row = (
        await conn.execute(
            update(PaymentRequest)
            .where(PaymentRequest.id == request_id)
            .values(status="cancelled", updated_at=now)
            .returning(PaymentRequest)
        )
    ).mappings().one()
    await log_payment_event(
        conn, user_id=user["id"], action="cancelled", kind=pr["kind"], request_id=request_id,
        detail="Cancelled by the user",
    )
    await conn.commit()
    return PaymentRequestResponse(**row)


@router.post("/submit", response_model=PaymentRequestResponse)
async def submit_payment_request(
    file: UploadFile = File(...),
    kind: str = Form("pro"),
    conn: AsyncConnection = Depends(get_db_conn),
    telegram_id: str = Depends(telegram_id_header),
) -> PaymentRequestResponse:
    """Accepts a payment screenshot from the user and creates a pending Payment Request."""
    tg_id = _parse_tg_id(telegram_id)
    kind = _normalize_kind(kind)

    # 1. Verify user and every rule that doesn't need the image, before touching storage
    user = await _get_user(conn, tg_id)
    offer_price = await PromoReferralService.offer_price_for(conn, user)
    error = _eligibility_error(user, kind, await most_repeated.get_rules(conn), offer_price)
    if error:
        status_code = 403 if "Upgrade to PRO" in error else 400
        raise HTTPException(status_code=status_code, detail=error)
    target_department_id = user["secondary_department_id"] if kind == "dual_department" else None

    pending = await _pending_request(conn, user["id"], kind)
    if pending:
        await log_payment_event(
            conn, user_id=user["id"], action="blocked_pending", kind=kind, request_id=pending["id"],
            detail="Upload refused: a receipt is already pending",
        )
        await conn.commit()
        raise HTTPException(
            status_code=409,
            detail={"code": "pending_exists", "message": "You already have a payment under review.",
                    "request_id": str(pending["id"])},
        )

    if await _submissions_last_day(conn, user["id"]) >= settings.PAYMENT_MAX_SUBMISSIONS_PER_DAY:
        await log_payment_event(conn, user_id=user["id"], action="blocked_limit", kind=kind, detail=_limit_message())
        await conn.commit()
        raise HTTPException(status_code=429, detail={"code": "limit_reached", "message": _limit_message()})

    # 2. Validate the file: size cap and real image bytes (the name and content-type can lie)
    file_bytes = await file.read(settings.PAYMENT_MAX_UPLOAD_BYTES + 1)
    content_type = _image_type(file_bytes)
    if len(file_bytes) > settings.PAYMENT_MAX_UPLOAD_BYTES or not content_type:
        reason = "too large" if len(file_bytes) > settings.PAYMENT_MAX_UPLOAD_BYTES else "not an image"
        await log_payment_event(conn, user_id=user["id"], action="blocked_file", kind=kind, detail=f"File {reason}")
        await conn.commit()
        if reason == "too large":
            raise HTTPException(status_code=413, detail="Receipt image is too large")
        raise HTTPException(status_code=400, detail="Receipt must be a JPEG, PNG or WEBP image")

    # 3. Upload to Supabase Storage
    ext = content_type.split("/")[1].replace("jpeg", "jpg")
    file_name = f"{user['id']}_{_uuid.uuid4()}.{ext}"
    bucket = get_supabase().storage.from_(RECEIPTS_BUCKET)
    try:
        # The supabase client is synchronous: run it in a worker thread so a slow
        # upload doesn't freeze the event loop (and every other user) while it runs.
        await asyncio.to_thread(
            bucket.upload,
            path=file_name,
            file=file_bytes,
            file_options={"content-type": content_type},
        )
        public_url = await asyncio.to_thread(bucket.get_public_url, file_name)
    except Exception as e:
        logger.error(f"Failed to upload screenshot: {e}")
        raise HTTPException(status_code=500, detail="Failed to upload screenshot to storage")

    # 4. Re-check under a per-user lock: a parallel upload may have finished meanwhile
    await _lock_user_payments(conn, user["id"])
    if await _pending_request(conn, user["id"], kind):
        await conn.rollback()
        try:
            await asyncio.to_thread(bucket.remove, [file_name])
        except Exception:
            logger.warning("Failed to remove duplicate receipt %s", file_name)
        raise HTTPException(
            status_code=409,
            detail={"code": "pending_exists", "message": "You already have a payment under review."},
        )

    new_id = _uuid.uuid4()
    now = datetime.datetime.now(datetime.timezone.utc)
    stmt = (
        pg_insert(PaymentRequest)
        .values(
            id=new_id,
            user_id=user["id"],
            screenshot_url=public_url,
            status="pending",
            kind=kind,
            target_department_id=target_department_id,
            amount_birr=offer_price if kind == OFFER_KIND else None,
            created_at=now,
            updated_at=now,
        )
        .returning(PaymentRequest)
    )
    row = (await conn.execute(stmt)).mappings().one()
    await log_payment_event(conn, user_id=user["id"], action="submitted", kind=kind, request_id=new_id)
    await conn.commit()
    return PaymentRequestResponse(**row)
