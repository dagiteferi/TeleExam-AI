from __future__ import annotations

import datetime
import json
import random
import uuid
from typing import Literal

import structlog
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection
from fastapi import HTTPException, status

from app.db.redis import (
    get_session_key,
    get_active_session_key,
    get_qtoken_key,
    get_question_served_time_key,
    get_flag_key,
)
from app.models.department import Department
from app.models.course import Course
from app.models.topic import Topic
from app.models.question import Question
from app.models.past_exam import PastExam, PastExamQuestion
from app.models.exam_template import ExamTemplate, ExamTemplateTopic
from app.models.user import User
from app.services.access_service import AccessService, UserAccess
from app.services.invitation_service import InvitationService
from app.schemas.sessions import (
    SessionMode,
    StartSessionRequest,
    StartSessionResponse,
    QuestionPayload,
    GetQuestionResponse,
    SubmitAnswerRequest,
    SubmitAnswerResponse,
    NextResponse,
    SubmitSessionResponse,
)
from app.core.config import settings
from app.core.utils import armor_text

logger = structlog.get_logger(__name__)


# Max questions in one Review My Mistakes session (most recent mistakes first)
REVIEW_MISTAKES_LIMIT = 20


class SessionService:
    def __init__(self, redis_client: Redis):
        self.redis = redis_client

    # Removed local _armor_text and used utility

    @staticmethod
    def _is_same_target(session_data: dict, request: StartSessionRequest) -> bool:
        """True if the existing session was started for the same exam/course/topic as this request."""
        if request.review_mistakes or session_data.get("review_mistakes") == "1":
            return (
                request.review_mistakes
                and session_data.get("review_mistakes") == "1"
                and session_data.get("review_question_id", "") == str(request.review_question_id or "")
            )
        if request.common_topic_id or session_data.get("common_topic_id"):
            return session_data.get("common_topic_id", "") == str(request.common_topic_id or "")
        if request.past_exam_id:
            return session_data.get("past_exam_id") == str(request.past_exam_id)
        if request.topic_id:
            return session_data.get("topic_id") == str(request.topic_id)
        if request.course_id:
            return session_data.get("course_id") == str(request.course_id) and not session_data.get("past_exam_id")
        return True

    async def start_session(
        self,
        conn: AsyncConnection,
        telegram_id: int,
        user_id: uuid.UUID,
        request: StartSessionRequest,
        access: UserAccess | None = None,
    ) -> StartSessionResponse:
        """`access` can be passed when the caller already loaded the user, saving a lookup."""
        # 1. Enforce single active session per user per mode
        active_session_key = get_active_session_key(user_id, request.mode)
        existing_session_id = await self.redis.get(active_session_key)

        if existing_session_id:
            # Check if the existing session is still valid
            session_data = await self.redis.hgetall(get_session_key(existing_session_id))
            if session_data and session_data.get("status") == "in_progress":
                # Check for session expiration
                import time
                if session_data.get("deadline_ts") and time.time() > float(session_data["deadline_ts"]):
                    # Session expired! Clean it up and allow new session
                    await self.redis.delete(active_session_key)
                elif not self._is_same_target(session_data, request):
                    # User picked a different exam/course/topic: abandon the old session instead of resuming it
                    await self.redis.hset(get_session_key(existing_session_id), "status", "abandoned")
                    await self.redis.delete(active_session_key)
                    logger.info("Abandoned active session for new target", session_id=existing_session_id, user_id=str(user_id), mode=request.mode)
                else:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail={
                            "error": {
                                "code": "active_session_exists",
                                "message": f"An active {request.mode} session already exists.",
                                "session_id": existing_session_id,
                            }
                        },
                    )
            else:
                # Clean up stale active session pointer
                await self.redis.delete(active_session_key)

        # 2. Validate user eligibility and retrieve questions
        question_ids: list[uuid.UUID] = []
        review_trial = False  # free-trial mistakes review: each answer uses a free try
        total_questions: int = 0
        session_ttl_seconds: int = 0
        deadline_ts: float | None = None # Changed to float for timestamp
        seed = random.randint(0, 2**32 - 1) # For deterministic randomization
        title: str | None = None  # Human-readable name shown in progress/history

        if request.mode == "exam":
            if request.past_exam_id:
                # Fetch metadata for the selected departmental exam
                pe_meta = await conn.execute(
                    select(PastExam.department_id, PastExam.year, PastExam.semester, PastExam.course_id)
                    .where(PastExam.id == request.past_exam_id)
                )
                pe_data = pe_meta.fetchone()
                if not pe_data:
                    raise HTTPException(status_code=404, detail="Past exam not found")

                if access is None:
                    access = await AccessService.get_by_user_id(conn, user_id)
                if access and not access.can_use_department(pe_data.department_id):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail={
                            "error": {
                                "code": "department_locked",
                                "message": (
                                    f"This exam belongs to another department. "
                                    f"PRO students can unlock a second department for {settings.DUAL_DEPT_PRICE_BIRR} Birr."
                                ),
                            }
                        },
                    )

                # --- Referral Enforcement Guard ---
                invite_count = access.invite_count if access else 0
                fully_unlocked = bool(access and access.fully_unlocks(pe_data.department_id))

                if not fully_unlocked:
                    invite_config = await InvitationService.get_config(conn)
                    # Get all years for this dept
                    avail_years_res = await conn.execute(
                        select(PastExam.year).distinct().where(PastExam.department_id == pe_data.department_id).order_by(PastExam.year.asc())
                    )
                    avail_years = [r[0] for r in avail_years_res.fetchall()]
                    allowed_years = invite_config.calculate_allowed_years(
                        all_years_sorted_asc=avail_years,
                        invite_count=invite_count,
                    )
                    if pe_data.year not in allowed_years:
                        req_invites = invite_config.calculate_required_invites_for_year(
                            year=pe_data.year,
                            all_years_sorted_asc=avail_years,
                        )
                        if req_invites is None:
                            message = f"The {pe_data.year} exams are PRO-only. Upgrade to PRO for {settings.PRO_PRICE_BIRR} Birr to unlock everything."
                        else:
                            needed = max(1, req_invites - invite_count)
                            invite_phrase = f"{needed} more friend{'s' if needed > 1 else ''}"
                            message = f"Support our mission! Invite {invite_phrase} to unlock the {pe_data.year} exams, or upgrade to PRO for {settings.PRO_PRICE_BIRR} Birr to unlock everything."
                        raise HTTPException(
                            status_code=status.HTTP_403_FORBIDDEN,
                            detail={"error": {"code": "year_locked", "message": message}}
                        )
                # ----------------------------------

                
                request.course_id = pe_data.course_id
                title = f"{pe_data.year} {pe_data.semester.title()} Exam"
                request.department_id = pe_data.department_id

                # Fetch all questions for this departmental exam across ALL courses in that year/semester
                questions = await conn.scalars(
                    select(Question.id)
                    .join(PastExamQuestion, Question.id == PastExamQuestion.question_id)
                    .join(PastExam, PastExamQuestion.past_exam_id == PastExam.id)
                    .where(
                        PastExam.department_id == pe_data.department_id,
                        PastExam.year == pe_data.year,
                        PastExam.semester == pe_data.semester,
                        Question.is_active == True
                    )
                )
                question_ids = questions.all()
                total_questions = len(question_ids)
                if total_questions == 0:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail={"error": {"code": "no_questions_found", "message": "No questions found for the selected past exam."}},
                    )
                session_ttl_seconds = settings.DEFAULT_EXAM_TTL_SECONDS
                deadline_ts = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=session_ttl_seconds)).timestamp()
            elif request.course_id:
                # DEFAULT: Start session based on an Exam Template
                exam_template = await conn.scalar(
                    select(ExamTemplate).where(
                        ExamTemplate.course_id == request.course_id, ExamTemplate.mode == "exam", ExamTemplate.is_active == True
                    )
                )
                if not exam_template:
                    # If no specific template, just grab questions from the course as a fallback exam
                    questions = await conn.scalars(
                        select(Question.id).where(Question.course_id == request.course_id, Question.is_active == True)
                    )
                    question_ids = questions.all()
                else:
                    # For now, fetch course questions
                    questions = await conn.scalars(
                        select(Question.id).where(Question.course_id == request.course_id, Question.is_active == True)
                    )
                    question_ids = questions.all()
                    
                    if len(question_ids) < exam_template.question_count:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail={"error": {"code": "not_enough_questions", "message": "Not enough active questions available for this exam."}},
                        )
                    
                    # Shuffle and slice
                    rng = random.Random(seed)
                    rng.shuffle(question_ids)
                    question_ids = question_ids[:exam_template.question_count]

                total_questions = len(question_ids)
                if total_questions == 0:
                    raise HTTPException(
                         status_code=status.HTTP_400_BAD_REQUEST,
                         detail={"error": {"code": "not_enough_questions", "message": "No questions found for this course."}},
                    )

                session_ttl_seconds = exam_template.duration_seconds + settings.EXAM_GRACE_PERIOD_SECONDS if (exam_template and exam_template.duration_seconds) else settings.DEFAULT_EXAM_TTL_SECONDS
                deadline_ts = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=exam_template.duration_seconds)).timestamp() if (exam_template and exam_template.duration_seconds) else None
            
            # Common Shuffle (re-randomize if based on specific past exam)
            if question_ids:
                rng = random.Random(seed)
                rng.shuffle(question_ids)

        elif request.mode == "practice" and request.review_mistakes:
            # Review My Mistakes: the student's open mistakes in their current department.
            # "Try again" starts at the chosen question and continues (Next) through the other
            # mistakes in list order. PRO: all of them. Free trial: only the newest few, and each
            # answered question uses one free try (checked in submit_answer).
            from app.services import mistakes_trial
            from app.services.analytics_service import AnalyticsService
            if access is None:
                access = await AccessService.get_by_user_id(conn, user_id)
            dept_id = access.effective_department_id if access else None
            is_pro = bool(access and access.has_pro)
            pro_required = HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"error": {"code": "pro_required", "message": "Review My Mistakes is a PRO feature."}},
            )
            trial_used = HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"error": {"code": "trial_used", "message": "Your free tries are used up. Upgrade to PRO."}},
            )
            analytics = AnalyticsService()
            if is_pro:
                pool = await analytics.get_open_mistake_ids(conn, user_id, dept_id, limit=REVIEW_MISTAKES_LIMIT)
            else:
                if not request.review_question_id:
                    raise pro_required  # "Practice all mistakes" is PRO only
                tries_left, _ = await mistakes_trial.trial_left(self.redis, telegram_id)
                if tries_left <= 0:
                    raise trial_used
                pool = await analytics.get_open_mistake_ids(
                    conn, user_id, dept_id, limit=mistakes_trial.FREE_VISIBLE_MISTAKES
                )

            if request.review_question_id:
                if request.review_question_id not in pool:
                    # Still an open mistake? (PRO: it may be older than the first page of the pool)
                    still_open = await analytics.get_open_mistake_ids(
                        conn, user_id, dept_id, limit=1, question_id=request.review_question_id
                    )
                    if not still_open:
                        raise HTTPException(
                            status_code=status.HTTP_404_NOT_FOUND,
                            detail={"error": {"code": "no_mistakes", "message": "This question is no longer in your mistakes."}},
                        )
                    if not is_pro:
                        raise pro_required  # free users can only retry the mistakes they can see
                # Chosen question first, then the rest of the mistakes in list order
                question_ids = [request.review_question_id] + [q for q in pool if q != request.review_question_id]
                question_ids = question_ids[:REVIEW_MISTAKES_LIMIT]
            else:
                question_ids = pool
                rng = random.Random(seed)
                rng.shuffle(question_ids)

            if not question_ids:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"error": {"code": "no_mistakes", "message": "You have no mistakes to review right now."}},
                )
            review_trial = not is_pro
            total_questions = len(question_ids)
            title = "Review My Mistakes"
            session_ttl_seconds = settings.DEFAULT_PRACTICE_TTL_SECONDS
            deadline_ts = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=total_questions * 90)).timestamp()

        elif request.mode == "practice" and request.common_topic_id:
            # Most Repeated: practise one repeated topic. The service checks the menu is on, the topic
            # is in the student's department and within their free / PRO / add-on limit.
            from app.services import most_repeated_service
            if access is None:
                access = await AccessService.get_by_user_id(conn, user_id)
            topic_title, question_ids = await most_repeated_service.open_topic_questions(
                conn, access, request.common_topic_id)
            rng = random.Random(seed)
            rng.shuffle(question_ids)
            total_questions = len(question_ids)
            title = f"🔁 {topic_title}"
            session_ttl_seconds = settings.DEFAULT_PRACTICE_TTL_SECONDS
            deadline_ts = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=total_questions * 90)).timestamp()

        elif request.mode == "practice":
            if access is None:
                access = await AccessService.get_by_user_id(conn, user_id)
            target_dept = None
            if request.course_id:
                target_dept = await conn.scalar(select(Course.department_id).where(Course.id == request.course_id))
            elif request.topic_id:
                target_dept = await conn.scalar(
                    select(Course.department_id)
                    .join(Topic, Topic.course_id == Course.id)
                    .where(Topic.id == request.topic_id)
                )
            if access and target_dept and not access.can_use_department(target_dept):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail={
                        "error": {
                            "code": "department_locked",
                            "message": (
                                f"This course belongs to another department. "
                                f"PRO students can unlock a second department for {settings.DUAL_DEPT_PRICE_BIRR} Birr."
                            ),
                        }
                    },
                )

            # Enforce invite-based course locks (same ordering/rules as the course discovery list)
            if target_dept and not (access and access.fully_unlocks(target_dept)):
                target_course = request.course_id or await conn.scalar(
                    select(Topic.course_id).where(Topic.id == request.topic_id)
                )
                from app.services.question_service import QuestionService
                dept_courses = await QuestionService().get_available_courses(conn, telegram_id, department_id=target_dept, access=access)
                locked = next((c for c in dept_courses if c["id"] == target_course and c["is_locked"]), None)
                if locked:
                    req_invites = locked["required_invites"]
                    invite_count = access.invite_count if access else 0
                    if req_invites is None:
                        message = f"This course is PRO-only. Upgrade to PRO for {settings.PRO_PRICE_BIRR} Birr to unlock everything."
                    else:
                        needed = max(1, req_invites - invite_count)
                        message = f"Invite {needed} more friend{'s' if needed > 1 else ''} to unlock this course, or upgrade to PRO for {settings.PRO_PRICE_BIRR} Birr to unlock everything."
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail={"error": {"code": "course_locked", "message": message}},
                    )

            if request.topic_id:
                questions = await conn.scalars(
                    select(Question.id).where(Question.topic_id == request.topic_id, Question.is_active == True)
                )
            elif request.course_id:
                questions = await conn.scalars(
                    select(Question.id).where(Question.course_id == request.course_id, Question.is_active == True)
                )
            else:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"error": {"code": "missing_topic_or_course_id", "message": "topic_id or course_id is required for practice mode"}},
                )
            
            question_ids = questions.all()
            total_questions = len(question_ids)
            if total_questions == 0:
                 raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"error": {"code": "no_questions_found", "message": "No active questions found for the selected topic or course."}},
                )
            
            rng = random.Random(seed)
            rng.shuffle(question_ids)
            session_ttl_seconds = settings.DEFAULT_PRACTICE_TTL_SECONDS

            # Optionally add a deadline based on question count if template is missing
            deadline_ts = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=total_questions * 90)).timestamp() 

        elif request.mode == "quiz":
            if not request.topic_id and not request.course_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"error": {"code": "missing_topic_or_course_id", "message": "topic_id or course_id is required for quiz mode"}},
                )
            
            # For quiz, either topic_id or course_id can be used
            if request.topic_id:
                questions = await conn.scalars(
                    select(Question.id).where(Question.topic_id == request.topic_id, Question.is_active == True)
                )
            elif request.course_id:
                questions = await conn.scalars(
                    select(Question.id).where(Question.course_id == request.course_id, Question.is_active == True)
                )
            else:
                # Should not happen due to previous check
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"error": {"code": "invalid_quiz_params", "message": "Invalid parameters for quiz mode."}},
                )
            
            question_ids = questions.all()
            total_questions = len(question_ids)
            if total_questions == 0:
                 raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"error": {"code": "no_questions_found", "message": "No active questions found for this quiz."}},
                )
            
            # Shuffle questions deterministically
            rng = random.Random(seed)
            rng.shuffle(question_ids)

            if request.question_count:
                question_ids = question_ids[:request.question_count]
                total_questions = len(question_ids)
            else:
                # Default quiz question count
                question_ids = question_ids[:settings.DEFAULT_QUIZ_QUESTION_COUNT]
                total_questions = len(question_ids)

            session_ttl_seconds = settings.DEFAULT_QUIZ_TTL_SECONDS
        
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"error": {"code": "invalid_mode", "message": "Invalid session mode specified."}},
            )

        if not question_ids:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error": {"code": "no_questions_found", "message": "No questions found for the selected criteria."}},
            )

        if not title:
            if request.topic_id:
                title = await conn.scalar(select(Topic.name).where(Topic.id == request.topic_id))
            elif request.course_id:
                title = await conn.scalar(select(Course.name).where(Course.id == request.course_id))

        # 3. Create session in Redis
        session_id = str(uuid.uuid4())
        session_key = get_session_key(session_id)
        start_time = datetime.datetime.now(datetime.timezone.utc)

        session_data = {
            "session_id": session_id,
            "user_id": str(user_id),
            "telegram_id": telegram_id,
            "mode": request.mode,
            "status": "in_progress",
            "question_ids": json.dumps([str(q_id) for q_id in question_ids]),
            "current_index": 0,
            "answers": json.dumps({}),
            "start_time": start_time.isoformat(),
            "mode": request.mode,
            "course_id": str(request.course_id) if request.course_id else "",
            "topic_id": str(request.topic_id) if request.topic_id else "",
            "common_topic_id": str(request.common_topic_id) if request.common_topic_id else "",
            "past_exam_id": str(request.past_exam_id) if request.past_exam_id else "",
            "exam_template_id": str(request.exam_template_id) if request.exam_template_id else None,
            "deadline_ts": deadline_ts,
            "seed": seed,
            "total_questions": total_questions,
            "title": title,
            "review_mistakes": "1" if request.review_mistakes else None,
            "review_question_id": str(request.review_question_id) if request.review_question_id else None,
            "review_trial": "1" if review_trial else None,
        }

        # Store session data in Redis Hash
        # Filter out None values for Redis hset mapping
        filtered_session_data = {k: v for k, v in session_data.items() if v is not None}
        await self.redis.hset(session_key, mapping=filtered_session_data)
        await self.redis.expire(session_key, session_ttl_seconds)

        # Set active session pointer with SETNX
        setnx_result = await self.redis.setnx(active_session_key, session_id)
        if not setnx_result:
            # This case should ideally be caught earlier, but as a fallback
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "error": {
                        "code": "active_session_exists",
                        "message": f"An active {request.mode} session already exists (SETNX failed).",
                        "session_id": existing_session_id,
                    }
                },
            )
        await self.redis.expire(active_session_key, session_ttl_seconds) # Align TTL

        logger.info("Session started", session_id=session_id, user_id=str(user_id), mode=request.mode, total_questions=total_questions)

        return StartSessionResponse(
            session_id=uuid.UUID(session_id),
            mode=request.mode,
            status="in_progress",
            question_count=total_questions,
            ttl_seconds=session_ttl_seconds,
            deadline_ts=int(deadline_ts) if deadline_ts else None,
        )

    async def get_session_metadata(self, session_id: uuid.UUID, telegram_id: int) -> dict:
        session_key = get_session_key(str(session_id))
        session_data = await self.redis.hgetall(session_key)
        
        if not session_data:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"error": {"code": "session_not_found", "message": "Session not found."}}
            )
        
        if int(session_data["telegram_id"]) != telegram_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"error": {"code": "access_denied", "message": "Access denied."}}
            )

        # Convert simple types for return
        return {
            "session_id": str(session_id),
            "status": session_data.get("status"),
            "mode": session_data.get("mode"),
            "current_index": int(session_data.get("current_index", 0)),
            "total_questions": int(session_data.get("total_questions", 0)),
            "deadline_ts": int(float(session_data.get("deadline_ts"))) if session_data.get("deadline_ts") else None,
            "start_time": session_data.get("start_time"),
        }

    async def get_question(self, conn: AsyncConnection, telegram_id: int, session_id: uuid.UUID) -> GetQuestionResponse:
        session_key = get_session_key(str(session_id))
        session_data = await self.redis.hgetall(session_key)
        
        if not session_data:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"error": {"code": "session_not_found", "message": "Session not found."}})
        
        if int(session_data["telegram_id"]) != telegram_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"error": {"code": "access_denied", "message": "Access denied."}})

        if session_data["status"] != "in_progress":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"error": {"code": "invalid_status", "message": f"Session status is {session_data['status']}"}})

        # Deadline check
        if session_data.get("deadline_ts"):
            import time
            if time.time() > float(session_data["deadline_ts"]):
                 raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"error": {"code": "session_expired", "message": "The exam deadline has passed."}})

        current_index = int(session_data["current_index"])
        question_ids = json.loads(session_data["question_ids"])
        
        if current_index >= len(question_ids):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"error": {"code": "end_of_session", "message": "No more questions."}})
            
        question_uuid = question_ids[current_index]
        from app.models.past_exam import PastExam, PastExamQuestion
        from app.models.bookmark import Bookmark
        # Bookmark flag comes back with the question so it costs no extra round trip
        is_bookmarked = (
            select(Bookmark.id)
            .where(Bookmark.user_id == uuid.UUID(session_data["user_id"]), Bookmark.question_id == Question.id)
            .exists()
        )
        query = (
            select(
                Question.prompt,
                Question.choice_a,
                Question.choice_b,
                Question.choice_c,
                Question.choice_d,
                PastExam.year,
                PastExam.semester,
                is_bookmarked.label("is_bookmarked"),
            )
            .outerjoin(PastExamQuestion, Question.id == PastExamQuestion.question_id)
            .outerjoin(PastExam, PastExamQuestion.past_exam_id == PastExam.id)
            .where(Question.id == question_uuid)
            .order_by(PastExam.year.desc())
            .limit(1)
        )
        result = await conn.execute(query)
        row = result.fetchone()
        
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"error": {"code": "question_not_found", "message": "Question data unavailable."}})
        
        # Issue qtoken
        import secrets
        from app.core.config import settings
        qtoken = secrets.token_urlsafe(16)
        qtoken_key = get_qtoken_key(session_data["user_id"], str(session_id), question_uuid)
        await self.redis.set(qtoken_key, qtoken, ex=settings.QTOKEN_TTL_SECONDS)
        
        # Track served time
        served_time_key = get_question_served_time_key(str(session_id), current_index)
        await self.redis.set(served_time_key, datetime.datetime.now(datetime.timezone.utc).timestamp(), ex=3600)

        # Build payload using the row attributes
        payload = QuestionPayload(
            question_id=uuid.UUID(question_uuid),
            index=current_index,
            total=int(session_data["total_questions"]),
            prompt=armor_text(row.prompt, session_data["telegram_id"]),
            image_url=None, # Removed as per request
            options=[row.choice_a, row.choice_b, row.choice_c, row.choice_d],
            choice_a=row.choice_a,
            choice_b=row.choice_b,
            choice_c=row.choice_c,
            choice_d=row.choice_d,
            qtoken=qtoken,
            year=row.year,
            semester=row.semester,
            is_bookmarked=bool(row.is_bookmarked)
        )
        
        return GetQuestionResponse(session_id=session_id, question=payload)

    async def submit_answer(self, conn: AsyncConnection, telegram_id: int, session_id: uuid.UUID, request: SubmitAnswerRequest) -> SubmitAnswerResponse:
        session_key = get_session_key(str(session_id))
        session_data = await self.redis.hgetall(session_key)
        
        if not session_data or session_data["status"] != "in_progress":
             raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"error": {"code": "session_inactive", "message": "Session is inactive."}})

        if int(session_data["telegram_id"]) != telegram_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"error": {"code": "access_denied", "message": "Access denied."}})

        # Deadline check
        if session_data.get("deadline_ts"):
            import time
            if time.time() > float(session_data["deadline_ts"]):
                 raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"error": {"code": "session_expired", "message": "The exam deadline has passed."}})

        current_index = int(session_data["current_index"])
        question_ids = json.loads(session_data["question_ids"])
        current_question_id = question_ids[current_index]
        
        if str(request.question_id) != current_question_id:
             raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"error": {"code": "question_mismatch", "message": "Out of sync."}})

        # Validate qtoken
        qtoken_key = get_qtoken_key(session_data["user_id"], str(session_id), current_question_id)
        stored_token = await self.redis.get(qtoken_key)
        if not stored_token or stored_token != request.qtoken:
             raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"error": {"code": "invalid_qtoken", "message": "Token expired or invalid."}})
        
        # Free-trial mistakes review: every answered question uses one free try.
        # Checked before the qtoken is spent, so a blocked user keeps the question token.
        if session_data.get("review_trial") == "1":
            from app.services import mistakes_trial
            # The user may have become PRO after this session started: no trial limit then.
            access = await AccessService.get_by_telegram_id(conn, telegram_id)
            if access and access.has_pro:
                await self.redis.hdel(session_key, "review_trial")  # stop checking for this session
            elif not await mistakes_trial.consume_try(self.redis, telegram_id):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail={"error": {"code": "trial_used", "message": "Your free tries are used up. Upgrade to PRO."}},
                )

        await self.redis.delete(qtoken_key) # single-use

        # --- Behavioral Anti-Cheat: Speed Detection ---
        served_time_key = get_question_served_time_key(str(session_id), current_index)
        served_time_ts = await self.redis.get(served_time_key)
        if served_time_ts:
            response_time = datetime.datetime.now(datetime.timezone.utc).timestamp() - float(served_time_ts)
            
            # If answering faster than humanly possible (e.g. < 1.5 seconds)
            SUSPICIOUS_THRESHOLD = 1.5 
            if response_time < SUSPICIOUS_THRESHOLD:
                user_flag_key = get_flag_key(session_data["user_id"])
                # Increment flag count for this user
                flags = await self.redis.incr(user_flag_key)
                await self.redis.expire(user_flag_key, 86400 * 7) # Keep flags for 7 days
                
                logger.warning(
                    "Suspicious rapid answering detected",
                    user_id=session_data["user_id"],
                    session_id=str(session_id),
                    response_time=response_time,
                    flags=flags
                )
                
                # If flagged too many times, we could auto-fail or mark for review
                if flags >= 10:
                    # Logic for shadow-banning or flagging the entire session
                    await self.redis.hset(session_key, "is_flagged", "true")

        await self.redis.delete(served_time_key)
        # -----------------------------------------------

        # Save answer
        answers = json.loads(session_data["answers"])
        answers[str(request.question_id)] = {
            "selected_choice": request.answer,
            "answered_at": datetime.datetime.now(datetime.timezone.utc).isoformat()
        }
        
        await self.redis.hset(session_key, "answers", json.dumps(answers))
        
        # Immediate feedback for practice/quiz
        is_correct = None
        explanation = None
        correct_choice = None
        if session_data["mode"] != "exam":
            result = await conn.execute(select(Question).where(Question.id == request.question_id))
            question = result.one_or_none()
            if question:
                is_correct = (request.answer == question.correct_choice)
                correct_choice = question.correct_choice
                explanation = question.explanation_static
                answers[str(request.question_id)]["is_correct"] = is_correct
            # Update Redis with correctness for summary later
            await self.redis.hset(session_key, "answers", json.dumps(answers))

        return SubmitAnswerResponse(accepted=True, is_correct=is_correct, explanation=explanation, correct_choice=correct_choice)

    async def next_question(self, telegram_id: int, session_id: uuid.UUID) -> NextResponse:
        session_key = get_session_key(str(session_id))
        session_data = await self.redis.hgetall(session_key)
        
        if not session_data:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

        if int(session_data["telegram_id"]) != telegram_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"error": {"code": "access_denied", "message": "Access denied."}})

        current_index = int(session_data["current_index"])
        total = int(session_data["total_questions"])
        
        if current_index + 1 >= total:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"error": {"code": "limit_reached", "message": "No more questions."}})

        # Increment index
        new_index = current_index + 1
        await self.redis.hset(session_key, "current_index", new_index)
        
        return NextResponse(session_id=session_id, index=new_index)

    async def submit_session(self, conn: AsyncConnection, telegram_id: int, session_id: uuid.UUID) -> SubmitSessionResponse:
        from app.models.exam_result import ExamResult
        from app.models.user_answer import UserAnswer
        
        session_key = get_session_key(str(session_id))
        session_data = await self.redis.hgetall(session_key)
        
        if not session_data or session_data["status"] == "completed":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"error": {"code": "already_submitted"}})

        if int(session_data["telegram_id"]) != telegram_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"error": {"code": "access_denied", "message": "Access denied."}})

        answers_dict = json.loads(session_data["answers"])
        question_ids = json.loads(session_data["question_ids"])
        
        # Map correct answers from DB
        questions_db = await conn.execute(select(Question.id, Question.correct_choice, Question.topic_id).where(Question.id.in_(question_ids)))
        q_map = {str(r.id): {"correct": r.correct_choice, "topic": r.topic_id} for r in questions_db}
        
        from app.services.analytics_service import AnalyticsService
        analytics = AnalyticsService()
        
        correct_count = 0
        wrong_count = 0
        topic_errors: dict[uuid.UUID, int] = {}
        for q_id, ans in answers_dict.items():
            if q_id in q_map:
                is_correct = (ans["selected_choice"] == q_map[q_id]["correct"])
                ans["is_correct"] = is_correct
                if is_correct:
                    correct_count += 1
                else:
                    wrong_count += 1
                    topic = q_map[q_id]["topic"]
                    topic_errors[topic] = topic_errors.get(topic, 0) + 1

        # Record topic errors for analytics in one statement instead of one per wrong answer
        await analytics.record_user_topic_errors(conn, uuid.UUID(session_data["user_id"]), topic_errors)

        answered_count = correct_count + wrong_count
        # Exams and quizzes are scored over every question in the session (unanswered = not correct).
        # Practice is open-ended (a whole course bank), so it is scored over what the student answered.
        if session_data["mode"] == "practice":
            scored_count = answered_count
        else:
            scored_count = len(question_ids)
        score_percent = round((correct_count / scored_count) * 100, 2) if scored_count > 0 else 0.0
        
        # Persist Result to Postgres
        from sqlalchemy import insert
        
        # FINAL SAFETY: Ensure course_id is not null for DB constraint
        final_course_id = None
        if session_data.get("course_id"):
            final_course_id = uuid.UUID(session_data["course_id"])
        else:
            # Fallback: get course_id from one of the questions in this session
            if question_ids:
                final_course_id = await conn.scalar(
                    select(Question.course_id).where(Question.id == question_ids[0])
                )

        res_stmt = insert(ExamResult).values(
            id=session_id,
            user_id=uuid.UUID(session_data["user_id"]),
            course_id=final_course_id,
            mode=session_data["mode"],
            question_count=scored_count,
            correct_count=correct_count,
            wrong_count=wrong_count,
            score_percent=score_percent,
            started_at=datetime.datetime.fromisoformat(session_data["start_time"]),
            submitted_at=datetime.datetime.now(datetime.timezone.utc),
            duration_seconds=int((datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(session_data["start_time"])).total_seconds()),
            metadata_={"seed": session_data["seed"], "title": session_data.get("title")}
        )
        
        await conn.execute(res_stmt)

        # Bulk insert answers
        if answers_dict:
            answers_stmt = insert(UserAnswer).values([
                {
                    "id": uuid.uuid4(),
                    "exam_result_id": session_id,
                    "user_id": uuid.UUID(session_data["user_id"]),
                    "question_id": uuid.UUID(q_id),
                    "topic_id": q_map[q_id]["topic"],
                    "selected_choice": ans["selected_choice"],
                    "is_correct": ans["is_correct"],
                    "answered_at": datetime.datetime.fromisoformat(ans["answered_at"])
                }
                for q_id, ans in answers_dict.items() if q_id in q_map
            ])
            await conn.execute(answers_stmt)
            
        await conn.commit()
        
        # Mark as completed in Redis
        await self.redis.hset(session_key, "status", "completed")
        # Pointer cleanup
        active_key = get_active_session_key(uuid.UUID(session_data["user_id"]), session_data["mode"])
        await self.redis.delete(active_key)

        return SubmitSessionResponse(
            session_id=session_id,
            mode=session_data["mode"],
            question_count=scored_count,
            correct_count=correct_count,
            wrong_count=wrong_count,
            score_percent=score_percent,
            submitted_at=datetime.datetime.now(datetime.timezone.utc),
            score=correct_count,
            total_questions=scored_count,
            message="Keep learning!" if score_percent < 50 else "Great job!",
        )

