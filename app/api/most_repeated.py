"""Student endpoints for Most Repeated: the student's department -> courses -> repeated topics.

To practise a topic, start a normal practice session:
    POST /api/sessions/start {"mode": "practice", "common_topic_id": "<topic_id>"}
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter

from app.api.deps import CurrentTelegramId, ReadDbConn
from app.schemas.most_repeated import RepeatedCoursesResponse, RepeatedTopicsResponse
from app.services import most_repeated_service as most_repeated
from app.services.access_service import AccessService

router = APIRouter(prefix="/most-repeated")


@router.get("/courses", response_model=RepeatedCoursesResponse)
async def my_courses(conn: ReadDbConn, telegram_id: CurrentTelegramId) -> RepeatedCoursesResponse:
    """Courses of the department the student is studying now that have repeated topics,
    with how many topics the student can open in each, and what they can buy to see more."""
    user = await AccessService.get_by_telegram_id(conn, telegram_id)
    return await most_repeated.student_courses(conn, user)


@router.get("/courses/{course_id}/topics", response_model=RepeatedTopicsResponse)
async def course_topics(course_id: uuid.UUID, conn: ReadDbConn,
                        telegram_id: CurrentTelegramId) -> RepeatedTopicsResponse:
    """Repeated topics of one course, most repeated first. Locked topics show only their counts."""
    user = await AccessService.get_by_telegram_id(conn, telegram_id)
    return await most_repeated.student_topics(conn, user, course_id)
