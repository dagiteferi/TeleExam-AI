"""Admin endpoints for Most Repeated.

Rules        GET/PUT/PATCH /admin/most-repeated/rules        menu on/off, topics per course, add-on price
Stats        GET           /admin/most-repeated/stats
Topics       GET           /admin/most-repeated/topics       filter by department / course / text
             GET/PATCH     /admin/most-repeated/topics/{id}  see questions; rename, edit summary, hide/show
Regroup      POST          /admin/most-repeated/topics/{id}/questions/{question_id}/move
Add-on       POST          /admin/most-repeated/grant | /revoke   give or remove the unlock by telegram_id

Add-on payments themselves are approved on the normal payments page (kind = "most_repeated").
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncConnection

from app.admin.deps import get_admin_db, require_permission, require_superadmin
from app.core.notify import send_telegram_message
from app.schemas.most_repeated import (
    AdminTopicDetail,
    AdminTopicItem,
    AdminTopicUpdate,
    MostRepeatedRules,
    MostRepeatedRulesResponse,
    MostRepeatedRulesUpdate,
    MostRepeatedStats,
    MoveQuestionRequest,
    RepeatedUnlockRequest,
    RepeatedUnlockResponse,
)
from app.services import most_repeated_service as most_repeated

router = APIRouter(prefix="/most-repeated")
content_admin = [Depends(require_permission("manage_content"))]


# ─── Rules ───────────────────────────────────────────────────────────────────

@router.get("/rules", response_model=MostRepeatedRulesResponse, dependencies=content_admin)
async def get_rules(conn: AsyncConnection = Depends(get_admin_db)) -> MostRepeatedRulesResponse:
    return await most_repeated.get_rules_response(conn)


@router.put("/rules", response_model=MostRepeatedRulesResponse, dependencies=[Depends(require_superadmin)])
async def replace_rules(body: MostRepeatedRules,
                        conn: AsyncConnection = Depends(get_admin_db)) -> MostRepeatedRulesResponse:
    response = await most_repeated.update_rules(conn, body)
    await conn.commit()
    return response


@router.patch("/rules", response_model=MostRepeatedRulesResponse, dependencies=[Depends(require_superadmin)])
async def change_rules(body: MostRepeatedRulesUpdate,
                       conn: AsyncConnection = Depends(get_admin_db)) -> MostRepeatedRulesResponse:
    response = await most_repeated.update_rules(conn, body)
    await conn.commit()
    return response


@router.get("/stats", response_model=MostRepeatedStats, dependencies=content_admin)
async def stats(conn: AsyncConnection = Depends(get_admin_db)) -> MostRepeatedStats:
    return await most_repeated.admin_stats(conn)


# ─── Topics ──────────────────────────────────────────────────────────────────

@router.get("/topics", response_model=list[AdminTopicItem], dependencies=content_admin)
async def list_topics(
    department_id: uuid.UUID | None = None,
    course_id: uuid.UUID | None = None,
    repeated_only: bool = True,
    include_hidden: bool = True,
    search: str | None = Query(None, max_length=100),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    conn: AsyncConnection = Depends(get_admin_db),
) -> list[AdminTopicItem]:
    return await most_repeated.admin_list_topics(
        conn, department_id=department_id, course_id=course_id, repeated_only=repeated_only,
        include_hidden=include_hidden, search=search, limit=limit, offset=offset)


@router.get("/topics/{topic_id}", response_model=AdminTopicDetail, dependencies=content_admin)
async def topic_detail(topic_id: uuid.UUID, conn: AsyncConnection = Depends(get_admin_db)) -> AdminTopicDetail:
    return await most_repeated.admin_topic_detail(conn, topic_id)


@router.patch("/topics/{topic_id}", response_model=AdminTopicDetail, dependencies=content_admin)
async def update_topic(topic_id: uuid.UUID, body: AdminTopicUpdate,
                       conn: AsyncConnection = Depends(get_admin_db)) -> AdminTopicDetail:
    """Rename a topic, fix its summary, or hide it (is_active = false) from students."""
    detail = await most_repeated.admin_update_topic(conn, topic_id, body)
    await conn.commit()
    return detail


@router.post("/topics/{topic_id}/questions/{question_id}/move", dependencies=content_admin)
async def move_question(topic_id: uuid.UUID, question_id: uuid.UUID, body: MoveQuestionRequest,
                        conn: AsyncConnection = Depends(get_admin_db)) -> dict:
    """Fix a wrong grouping: move a question to another topic of the same course, or into its own topic.
    Counts and exam lists of both topics are recalculated; a topic left empty is removed."""
    result = await most_repeated.admin_move_question(conn, topic_id, question_id, body.target_topic_id,
                                                     body.new_topic_title)
    await conn.commit()
    return result


# ─── Add-on (manual give / remove) ───────────────────────────────────────────

async def _set_unlock(body: RepeatedUnlockRequest, conn: AsyncConnection, unlocked: bool) -> RepeatedUnlockResponse:
    if not await most_repeated.admin_set_unlock(conn, body.telegram_id, unlocked):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": {"code": "user_not_found", "message": f"No user found with telegram_id={body.telegram_id}"}},
        )
    await conn.commit()
    if unlocked:
        await send_telegram_message(
            body.telegram_id,
            "🔁 <b>Most Repeated fully unlocked!</b>\n\n"
            "Every most repeated topic of your courses is now open to you while you are PRO.",
            refresh_menu=True,
        )
    state = "given" if unlocked else "removed"
    return RepeatedUnlockResponse(telegram_id=body.telegram_id, most_repeated_unlocked=unlocked,
                                  message=f"Most Repeated add-on {state} for telegram_id={body.telegram_id}.")


@router.post("/grant", response_model=RepeatedUnlockResponse, dependencies=[Depends(require_superadmin)])
async def grant_unlock(body: RepeatedUnlockRequest,
                       conn: AsyncConnection = Depends(get_admin_db)) -> RepeatedUnlockResponse:
    return await _set_unlock(body, conn, True)


@router.post("/revoke", response_model=RepeatedUnlockResponse, dependencies=[Depends(require_superadmin)])
async def revoke_unlock(body: RepeatedUnlockRequest,
                        conn: AsyncConnection = Depends(get_admin_db)) -> RepeatedUnlockResponse:
    return await _set_unlock(body, conn, False)
