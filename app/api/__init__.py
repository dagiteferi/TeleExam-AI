from __future__ import annotations
from fastapi import APIRouter, Depends
from app.api.deps import telegram_secret_header, telegram_id_header
from app.api.user import router as user_router
# from app.api.session import router as session_router # Removed
# from app.api.exam import router as exam_router # Removed
from app.api.sessions import router as sessions_router # Added
from app.api.results import router as results_router
from app.api.ai import router as ai_router
from app.api.questions import router as questions_router
from app.api.public import router as public_router
from app.api.progress import router as progress_router
from app.api.bookmarks import router as bookmarks_router
from app.api.payments import router as payments_router
from app.api.announcements import router as announcements_router
from app.api.promo_referral import router as promo_referral_router
from app.api.most_repeated import router as most_repeated_router

# Authenticated API (Requires Bot Headers)
api_router = APIRouter(
    prefix="/api",
    dependencies=[Depends(telegram_secret_header), Depends(telegram_id_header)]
)
api_router.include_router(user_router, tags=["users"])
api_router.include_router(sessions_router, tags=["sessions"])
api_router.include_router(results_router, tags=["results"])
api_router.include_router(ai_router, tags=["ai"])
api_router.include_router(questions_router, tags=["discovery"])
api_router.include_router(progress_router, tags=["progress"])
api_router.include_router(bookmarks_router, tags=["bookmarks"])
api_router.include_router(payments_router, tags=["payments"])
api_router.include_router(announcements_router, tags=["announcements"])
api_router.include_router(promo_referral_router, tags=["promo-referral"])
api_router.include_router(most_repeated_router, tags=["most-repeated"])

# Public API (No Bot Headers)
public_api_router = APIRouter(prefix="/api")
public_api_router.include_router(public_router, tags=["public"])