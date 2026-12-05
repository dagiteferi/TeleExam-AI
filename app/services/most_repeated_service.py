"""Most Repeated: Department -> Course -> the topics asked again and again in past exit exams.

Everything about the feature lives here:
  1. Rules       admin-configurable limits and add-on price (one JSON app setting, cached for 60 s)
  2. Access      how many topics per course a student can open (free / PRO / PRO + add-on)
  3. Student     the course list and topic list of the student's own department
  4. Practice    the question ids of one open topic (used by the session service)
  5. Admin       list / edit / hide topics, move a question, give or remove the add-on, stats

A topic is "repeated" when it has 2+ questions from 2+ different exam sittings. Only repeated, active
topics are shown to students; their order is the same everywhere (most exams first, then most questions).
"""
from __future__ import annotations

import datetime
import re
import time
import uuid
from dataclasses import dataclass

import structlog
from fastapi import HTTPException, status
from sqlalchemy import and_, delete, func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.config import settings
from app.models.app_setting import AppSetting
from app.models.common_topic import CommonTopic, CommonTopicQuestion
from app.models.course import Course
from app.models.department import Department
from app.models.past_exam import PastExam, PastExamQuestion
from app.models.payment_request import PaymentRequest
from app.models.question import Question
from app.models.user import User
from app.schemas.most_repeated import (
    AdminTopicDetail,
    AdminTopicItem,
    AdminTopicQuestion,
    AdminTopicUpdate,
    MostRepeatedRules,
    MostRepeatedRulesResponse,
    MostRepeatedRulesUpdate,
    MostRepeatedStats,
    RepeatedAccessView,
    RepeatedCourseItem,
    RepeatedCoursesResponse,
    RepeatedTopicItem,
    RepeatedTopicsResponse,
    UnlockOffer,
)
from app.services.access_service import UserAccess

logger = structlog.get_logger(__name__)

RULES_KEY = "most_repeated_rules"
ADDON_KIND = "most_repeated"          # payment_requests.kind for the add-on
_RULES_TTL_SECONDS = 60.0

# The one definition of "shown to students".
IS_REPEATED = and_(CommonTopic.is_active, CommonTopic.exam_count >= 2, CommonTopic.question_count >= 2)
# The one ordering of topics inside a course (position 0 = most repeated).
TOPIC_ORDER = (CommonTopic.exam_count.desc(), CommonTopic.question_count.desc(), CommonTopic.rank, CommonTopic.id)


def _error(code: int, error: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=code, detail={"error": {"code": error, "message": message, **extra}})


# ─── 1. Rules ────────────────────────────────────────────────────────────────

_rules_cache: tuple[float, MostRepeatedRules, datetime.datetime | None] | None = None


async def get_rules(conn: AsyncConnection) -> MostRepeatedRules:
    return await get_rules_response(conn)


async def get_rules_response(conn: AsyncConnection) -> MostRepeatedRulesResponse:
    global _rules_cache
    if _rules_cache and time.time() - _rules_cache[0] < _RULES_TTL_SECONDS:
        return MostRepeatedRulesResponse(**_rules_cache[1].model_dump(), updated_at=_rules_cache[2])
    row = (await conn.execute(
        select(AppSetting.value, AppSetting.updated_at).where(AppSetting.key == RULES_KEY))).one_or_none()
    rules, updated_at = MostRepeatedRules(), None
    if row and row.value:
        try:
            rules, updated_at = MostRepeatedRules.model_validate_json(row.value), row.updated_at
        except ValueError:
            logger.warning("Invalid most_repeated_rules setting; using defaults")
    _rules_cache = (time.time(), rules, updated_at)
    return MostRepeatedRulesResponse(**rules.model_dump(), updated_at=updated_at)


async def update_rules(conn: AsyncConnection,
                       payload: MostRepeatedRules | MostRepeatedRulesUpdate) -> MostRepeatedRulesResponse:
    """Full replace (MostRepeatedRules) or partial change (MostRepeatedRulesUpdate). Caller commits."""
    global _rules_cache
    current = await get_rules(conn)
    if isinstance(payload, MostRepeatedRulesUpdate):
        new = MostRepeatedRules(**{**current.model_dump(), **payload.model_dump(exclude_unset=True)})
    else:
        new = payload
    now = datetime.datetime.now(datetime.timezone.utc)
    await conn.execute(
        pg_insert(AppSetting)
        .values(key=RULES_KEY, value=new.model_dump_json(), is_public=False, created_at=now, updated_at=now,
                description="Most Repeated: menu on/off, topics per course for free and PRO students, "
                            "add-on price (Birr).")
        .on_conflict_do_update(index_elements=["key"], set_={"value": new.model_dump_json(), "updated_at": now})
    )
    _rules_cache = (time.time(), new, now)
    logger.info("Updated most repeated rules", rules=new.model_dump())
    return MostRepeatedRulesResponse(**new.model_dump(), updated_at=now)


def clear_rules_cache() -> None:
    global _rules_cache
    _rules_cache = None


# ─── 2. Access ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class RepeatedAccess:
    tier: str                    # free | pro | all
    per_course: int | None       # topics per course; None = no limit
    courses: int | None = None   # courses; None = no limit

    def is_open(self, position: int) -> bool:
        """position: 0-based place of the topic in its course's most-repeated list."""
        return self.per_course is None or position < self.per_course

    def course_open(self, position: int) -> bool:
        """position: 0-based place of the course in the department's course list (most repeated first)."""
        return self.courses is None or position < self.courses

    def view(self, rules: MostRepeatedRules) -> RepeatedAccessView:
        if self.tier == "free":
            unlock = UnlockOffer(next="pro", pro_price_birr=settings.PRO_PRICE_BIRR,
                                 addon_price_birr=rules.addon_price_birr, pro_per_course=rules.pro_per_course,
                                 pro_courses=rules.pro_courses)
        elif self.tier == "pro":
            unlock = UnlockOffer(next="addon", addon_price_birr=rules.addon_price_birr)
        else:
            unlock = None
        return RepeatedAccessView(tier=self.tier, courses=self.courses, per_course=self.per_course, unlock=unlock)


def access_for(user: UserAccess | None, rules: MostRepeatedRules) -> RepeatedAccess:
    """Admin full access or PRO + add-on: everything. PRO: pro_courses x pro_per_course.
    Everyone else: free_courses x free_per_course."""
    if user and (user.is_full_access or (user.has_pro and user.most_repeated_unlocked)):
        return RepeatedAccess("all", None, None)
    if user and user.has_pro:
        return RepeatedAccess("pro", rules.pro_per_course, rules.pro_courses)
    return RepeatedAccess("free", rules.free_per_course, rules.free_courses)


async def _enabled_rules(conn: AsyncConnection) -> MostRepeatedRules:
    rules = await get_rules(conn)
    if not rules.enabled:
        raise _error(status.HTTP_403_FORBIDDEN, "most_repeated_off", "Most Repeated is not available right now.")
    return rules


# ─── 3. Student views ────────────────────────────────────────────────────────

async def student_courses(conn: AsyncConnection, user: UserAccess | None) -> RepeatedCoursesResponse:
    """Courses of the student's current department that have repeated topics."""
    rules = await _enabled_rules(conn)
    department_id = user.effective_department_id if user else None
    if department_id is None:
        raise _error(status.HTTP_400_BAD_REQUEST, "department_required", "Choose your department first.")
    access = access_for(user, rules)
    department = await conn.scalar(select(Department.name).where(Department.id == department_id))
    courses = []
    for position, r in enumerate(await _department_courses(conn, department_id)):
        locked = not access.course_open(position)
        open_topics = 0 if locked else r.repeated if access.per_course is None else min(r.repeated, access.per_course)
        courses.append(RepeatedCourseItem(course_id=r.id, name=r.name, repeated_topics=r.repeated,
                                          open_topics=open_topics, locked=locked))
    return RepeatedCoursesResponse(department_id=department_id, department=department or "",
                                   courses=courses, access=access.view(rules))


async def _department_courses(conn: AsyncConnection, department_id: uuid.UUID) -> list:
    """The one order of courses (position 0 = most repeated topics). Course locks follow this order."""
    return (await conn.execute(
        select(Course.id, Course.name, func.count(CommonTopic.id).label("repeated"))
        .join(CommonTopic, CommonTopic.course_id == Course.id)
        .where(Course.department_id == department_id, Course.is_active, IS_REPEATED)
        .group_by(Course.id, Course.name)
        .order_by(func.count(CommonTopic.id).desc(), Course.name, Course.id)
    )).all()


async def _ensure_course_open(conn: AsyncConnection, access: RepeatedAccess, rules: MostRepeatedRules,
                              course) -> None:
    """Raise most_repeated_locked when the whole course is above the student's course limit."""
    if access.courses is None:
        return
    ordered = [c.id for c in await _department_courses(conn, course.department_id)]
    if course.id not in ordered or not access.course_open(ordered.index(course.id)):
        offer = access.view(rules).unlock
        raise _error(status.HTTP_403_FORBIDDEN, "most_repeated_locked",
                     "Unlock more Most Repeated courses to open this one.",
                     unlock=offer.model_dump() if offer else None)


async def _course_in_department(conn: AsyncConnection, user: UserAccess | None, course_id: uuid.UUID):
    course = (await conn.execute(
        select(Course.id, Course.name, Course.department_id).where(Course.id == course_id))).one_or_none()
    department_id = user.effective_department_id if user else None
    # Most Repeated is shown only for the department the student is studying now.
    if course is None or course.department_id != department_id:
        raise _error(status.HTTP_404_NOT_FOUND, "course_not_found", "Course not found in your department.")
    return course


async def _repeated_topics(conn: AsyncConnection, course_id: uuid.UUID) -> list:
    return (await conn.execute(
        select(CommonTopic).where(CommonTopic.course_id == course_id, IS_REPEATED).order_by(*TOPIC_ORDER)
    )).all()


async def student_topics(conn: AsyncConnection, user: UserAccess | None,
                         course_id: uuid.UUID) -> RepeatedTopicsResponse:
    """Repeated topics of one course; topics above the student's limit come back locked (no title)."""
    rules = await _enabled_rules(conn)
    course = await _course_in_department(conn, user, course_id)
    access = access_for(user, rules)
    await _ensure_course_open(conn, access, rules, course)
    items = []
    for position, t in enumerate(await _repeated_topics(conn, course_id)):
        locked = not access.is_open(position)
        items.append(RepeatedTopicItem(
            topic_id=None if locked else t.id, rank=position + 1,
            title=None if locked else t.title, summary=None if locked else t.summary,
            question_count=t.question_count, exam_count=t.exam_count, exams=list(t.exams), locked=locked))
    return RepeatedTopicsResponse(course_id=course.id, course=course.name, topics=items,
                                  access=access.view(rules))


# ─── 4. Practice ─────────────────────────────────────────────────────────────

async def open_topic_questions(conn: AsyncConnection, user: UserAccess | None,
                               topic_id: uuid.UUID) -> tuple[str, list[uuid.UUID]]:
    """(title, active question ids) of a topic the student may practise; raises a clear error otherwise."""
    rules = await _enabled_rules(conn)
    topic = (await conn.execute(select(CommonTopic).where(CommonTopic.id == topic_id, IS_REPEATED))).one_or_none()
    if topic is None:
        raise _error(status.HTTP_404_NOT_FOUND, "topic_not_found", "Topic not found.")
    course = await _course_in_department(conn, user, topic.course_id)
    access = access_for(user, rules)
    await _ensure_course_open(conn, access, rules, course)
    ordered = [t.id for t in await _repeated_topics(conn, topic.course_id)]
    if not access.is_open(ordered.index(topic.id)):
        offer = access.view(rules).unlock
        raise _error(status.HTTP_403_FORBIDDEN, "most_repeated_locked",
                     "Unlock more Most Repeated topics to practise this one.",
                     unlock=offer.model_dump() if offer else None)
    ids = (await conn.scalars(
        select(Question.id).join(CommonTopicQuestion, CommonTopicQuestion.question_id == Question.id)
        .where(CommonTopicQuestion.topic_id == topic_id, Question.is_active))).all()
    if not ids:
        raise _error(status.HTTP_404_NOT_FOUND, "no_questions_found", "This topic has no active questions.")
    return topic.title, list(ids)


# ─── 5. Admin ────────────────────────────────────────────────────────────────

MONTHS = {"hamle": "Hamle", "sene": "Sene", "sen e": "Sene", "tir": "Tir", "yekatit": "Yekatit"}


def sitting_name(year: int, semester: str | None) -> str:
    """Same cleaning as the import: '2015', 'hamle afternoon' -> '2015 Hamle'; no month -> '2015'."""
    rest = " ".join((semester or "").split()).lower()
    for key, name in MONTHS.items():
        if rest.startswith(key):
            return f"{year} {name}"
    return f"{year} {rest.title()}".strip()


def distinct_sittings(names: set[str]) -> list[str]:
    """A year-only sitting ('2016') may be the same exam as '2016 Sene': never count it twice."""
    return sorted(s for s in names if " " in s or not any(o.startswith(s + " ") for o in names))


async def recount_topic(conn: AsyncConnection, topic_id: uuid.UUID) -> None:
    """Recompute question_count / exam_count / exams after questions moved. Deletes a topic left empty."""
    rows = (await conn.execute(
        select(PastExam.year, PastExam.semester)
        .join(PastExamQuestion, PastExamQuestion.past_exam_id == PastExam.id)
        .join(CommonTopicQuestion, CommonTopicQuestion.question_id == PastExamQuestion.question_id)
        .where(CommonTopicQuestion.topic_id == topic_id))).all()
    count = await conn.scalar(select(func.count()).where(CommonTopicQuestion.topic_id == topic_id))
    if not count:
        await conn.execute(delete(CommonTopic).where(CommonTopic.id == topic_id))
        return
    exams = distinct_sittings({sitting_name(r.year, r.semester) for r in rows})
    await conn.execute(update(CommonTopic).where(CommonTopic.id == topic_id).values(
        question_count=count, exam_count=len(exams), exams=exams, updated_at=func.now()))


def _admin_item(t, department: str, course: str) -> AdminTopicItem:
    """t: a row with the common_topics columns."""
    return AdminTopicItem(
        topic_id=t.id, department=department, course_id=t.course_id, course=course, rank=t.rank, title=t.title,
        summary=t.summary, question_count=t.question_count, exam_count=t.exam_count, exams=list(t.exams),
        sure=t.sure, is_active=t.is_active, repeated=t.exam_count >= 2 and t.question_count >= 2)


async def admin_list_topics(conn: AsyncConnection, *, department_id: uuid.UUID | None = None,
                            course_id: uuid.UUID | None = None, repeated_only: bool = True,
                            include_hidden: bool = True, search: str | None = None,
                            limit: int = 50, offset: int = 0) -> list[AdminTopicItem]:
    query = (select(CommonTopic.__table__, Department.name.label("department"), Course.name.label("course"))
             .join(Course, Course.id == CommonTopic.course_id)
             .join(Department, Department.id == CommonTopic.department_id))
    if department_id:
        query = query.where(CommonTopic.department_id == department_id)
    if course_id:
        query = query.where(CommonTopic.course_id == course_id)
    if repeated_only:
        query = query.where(CommonTopic.exam_count >= 2, CommonTopic.question_count >= 2)
    if not include_hidden:
        query = query.where(CommonTopic.is_active)
    if search:
        like = f"%{search.strip()}%"
        query = query.where(or_(CommonTopic.title.ilike(like), Course.name.ilike(like)))
    rows = (await conn.execute(
        query.order_by(Department.name, Course.name, *TOPIC_ORDER).limit(limit).offset(offset))).all()
    return [_admin_item(r, r.department, r.course) for r in rows]


async def admin_topic_detail(conn: AsyncConnection, topic_id: uuid.UUID) -> AdminTopicDetail:
    row = (await conn.execute(
        select(CommonTopic.__table__, Department.name.label("department"), Course.name.label("course"))
        .join(Course, Course.id == CommonTopic.course_id)
        .join(Department, Department.id == CommonTopic.department_id)
        .where(CommonTopic.id == topic_id))).one_or_none()
    if row is None:
        raise _error(status.HTTP_404_NOT_FOUND, "topic_not_found", "Topic not found.")
    questions = (await conn.execute(
        select(Question.id, Question.prompt, Question.correct_choice)
        .join(CommonTopicQuestion, CommonTopicQuestion.question_id == Question.id)
        .where(CommonTopicQuestion.topic_id == topic_id).order_by(Question.created_at))).all()
    sittings = (await conn.execute(
        select(PastExamQuestion.question_id, PastExam.year, PastExam.semester)
        .join(PastExam, PastExam.id == PastExamQuestion.past_exam_id)
        .where(PastExamQuestion.question_id.in_([q.id for q in questions])))).all()
    exams_of: dict[uuid.UUID, set[str]] = {}
    for s in sittings:
        exams_of.setdefault(s.question_id, set()).add(sitting_name(s.year, s.semester))
    item = _admin_item(row, row.department, row.course)
    return AdminTopicDetail(**item.model_dump(), questions=[
        AdminTopicQuestion(question_id=q.id, prompt=q.prompt, correct_choice=q.correct_choice,
                           exams=sorted(exams_of.get(q.id, set()))) for q in questions])


async def admin_update_topic(conn: AsyncConnection, topic_id: uuid.UUID, body: AdminTopicUpdate) -> AdminTopicDetail:
    changes = body.model_dump(exclude_unset=True)
    if changes:
        result = await conn.execute(update(CommonTopic).where(CommonTopic.id == topic_id)
                                    .values(**changes, sure=True, updated_at=func.now()))
        if result.rowcount == 0:
            raise _error(status.HTTP_404_NOT_FOUND, "topic_not_found", "Topic not found.")
    return await admin_topic_detail(conn, topic_id)


async def admin_move_question(conn: AsyncConnection, topic_id: uuid.UUID, question_id: uuid.UUID,
                              target_topic_id: uuid.UUID | None, new_title: str | None) -> dict:
    """Move a question out of a wrongly grouped topic: into another topic of the same course, or alone."""
    source = (await conn.execute(select(CommonTopic).where(CommonTopic.id == topic_id))).one_or_none()
    linked = await conn.scalar(select(func.count()).where(
        CommonTopicQuestion.topic_id == topic_id, CommonTopicQuestion.question_id == question_id))
    if source is None or not linked:
        raise _error(status.HTTP_404_NOT_FOUND, "question_not_in_topic", "This question is not in this topic.")
    if target_topic_id is not None:
        target = (await conn.execute(select(CommonTopic).where(CommonTopic.id == target_topic_id))).one_or_none()
        if target is None or target.course_id != source.course_id or target.id == source.id:
            raise _error(status.HTTP_400_BAD_REQUEST, "bad_target_topic",
                         "Move the question to another topic of the same course.")
    else:
        prompt = await conn.scalar(select(Question.prompt).where(Question.id == question_id))
        target_topic_id = uuid.uuid4()
        last_rank = await conn.scalar(select(func.max(CommonTopic.rank)).where(
            CommonTopic.course_id == source.course_id)) or 0
        await conn.execute(insert(CommonTopic).values(
            id=target_topic_id, department_id=source.department_id, course_id=source.course_id,
            title=new_title or _short(prompt), summary="", question_count=1, exam_count=0, exams=[],
            rank=last_rank + 1, sure=True))
    await conn.execute(update(CommonTopicQuestion)
                       .where(CommonTopicQuestion.question_id == question_id)
                       .values(topic_id=target_topic_id))
    await recount_topic(conn, target_topic_id)
    await recount_topic(conn, topic_id)
    return {"question_id": str(question_id), "from_topic_id": str(topic_id), "to_topic_id": str(target_topic_id)}


def _short(text: str | None) -> str:
    words = re.sub(r"\s+", " ", text or "Other topic").strip().split(" ")
    return " ".join(words[:7])[:80]


async def admin_set_unlock(conn: AsyncConnection, telegram_id: int, unlocked: bool) -> bool:
    """Give or remove the Most Repeated add-on. Returns False if the user does not exist. Caller commits.
    Like Dual Degree it is an add-on to PRO: giving it to a non-PRO user is refused."""
    user = (await conn.execute(select(User.is_pro, User.is_full_access)
                               .where(User.telegram_id == telegram_id))).one_or_none()
    if user is None:
        return False
    if unlocked and not (user.is_pro or user.is_full_access):
        raise _error(status.HTTP_400_BAD_REQUEST, "pro_required",
                     "Most Repeated is an add-on to PRO. Make the user PRO first.")
    await conn.execute(update(User).where(User.telegram_id == telegram_id)
                       .values(most_repeated_unlocked=unlocked, updated_at=func.now()))
    return True


async def admin_stats(conn: AsyncConnection) -> MostRepeatedStats:
    repeated = and_(CommonTopic.exam_count >= 2, CommonTopic.question_count >= 2)
    totals = (await conn.execute(select(
        func.count(),
        func.count().filter(repeated, CommonTopic.is_active),
        func.count().filter(~CommonTopic.is_active),
        func.count(func.distinct(CommonTopic.course_id)).filter(repeated, CommonTopic.is_active),
    ))).one()
    by_department = dict((await conn.execute(
        select(Department.name, func.count(CommonTopic.id))
        .join(CommonTopic, CommonTopic.department_id == Department.id)
        .where(IS_REPEATED).group_by(Department.name).order_by(Department.name))).all())
    unlocked = await conn.scalar(select(func.count()).where(User.most_repeated_unlocked))
    pending = await conn.scalar(select(func.count()).where(
        PaymentRequest.kind == ADDON_KIND, PaymentRequest.status == "pending"))
    return MostRepeatedStats(topics=totals[0], repeated_topics=totals[1], hidden_topics=totals[2],
                             courses_with_repeats=totals[3], unlocked_students=unlocked or 0,
                             pending_addon_payments=pending or 0, by_department=by_department)
