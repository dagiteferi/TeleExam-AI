from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

Tier = Literal["free", "pro", "all"]


# ─── Admin-configurable rules (stored as one JSON app setting) ──────────────

class MostRepeatedRules(BaseModel):
    enabled: bool = Field(default=True, description="Show the Most Repeated menu in the bot.")
    free_courses: int = Field(default=2, ge=0, le=100,
                              description="Courses a FREE student can open (the most repeated courses first).")
    pro_courses: int = Field(default=5, ge=0, le=500,
                             description="Courses a PRO student can open (without the add-on).")
    free_per_course: int = Field(default=3, ge=0, le=50,
                                 description="Most repeated topics a FREE student can open in each course.")
    pro_per_course: int = Field(default=10, ge=0, le=200,
                                description="Most repeated topics a PRO student can open in each course "
                                            "(without the add-on).")
    addon_price_birr: int = Field(default=150, ge=0, le=100000,
                                  description="Price of the add-on that opens every topic (PRO students only).")


class MostRepeatedRulesUpdate(BaseModel):
    enabled: bool | None = None
    free_courses: int | None = Field(default=None, ge=0, le=100)
    pro_courses: int | None = Field(default=None, ge=0, le=500)
    free_per_course: int | None = Field(default=None, ge=0, le=50)
    pro_per_course: int | None = Field(default=None, ge=0, le=200)
    addon_price_birr: int | None = Field(default=None, ge=0, le=100000)


class MostRepeatedRulesResponse(MostRepeatedRules):
    updated_at: datetime | None = None


# ─── Student views ───────────────────────────────────────────────────────────

class UnlockOffer(BaseModel):
    """What the student can buy to see more topics."""
    next: Literal["pro", "addon"]
    pro_price_birr: int | None = None
    addon_price_birr: int
    pro_per_course: int | None = None
    pro_courses: int | None = None


class RepeatedAccessView(BaseModel):
    tier: Tier
    courses: int | None = Field(description="Courses the student can open; null = all.")
    per_course: int | None = Field(description="Topics the student can open per course; null = all.")
    unlock: UnlockOffer | None = None


class RepeatedCourseItem(BaseModel):
    course_id: UUID
    name: str
    repeated_topics: int = Field(description="Topics asked in 2+ different exams.")
    open_topics: int = Field(description="How many of them this student can open (0 when the course is locked).")
    locked: bool = Field(default=False, description="The whole course is locked for this student's plan.")


class RepeatedCoursesResponse(BaseModel):
    department_id: UUID
    department: str
    courses: list[RepeatedCourseItem]
    access: RepeatedAccessView


class RepeatedTopicItem(BaseModel):
    """A locked topic shows only how often it was asked: its title is what the student pays for."""
    topic_id: UUID | None
    rank: int
    title: str | None
    summary: str | None
    question_count: int
    exam_count: int
    exams: list[str]
    locked: bool


class RepeatedTopicsResponse(BaseModel):
    course_id: UUID
    course: str
    topics: list[RepeatedTopicItem]
    access: RepeatedAccessView


# ─── Admin views ─────────────────────────────────────────────────────────────

class AdminTopicItem(BaseModel):
    topic_id: UUID
    department: str
    course_id: UUID
    course: str
    rank: int
    title: str
    summary: str
    question_count: int
    exam_count: int
    exams: list[str]
    sure: bool
    is_active: bool
    repeated: bool


class AdminTopicQuestion(BaseModel):
    question_id: UUID
    prompt: str
    correct_choice: str
    exams: list[str]


class AdminTopicDetail(AdminTopicItem):
    questions: list[AdminTopicQuestion]


class AdminTopicUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=200)
    summary: str | None = Field(default=None, max_length=600)
    is_active: bool | None = None


class MoveQuestionRequest(BaseModel):
    """Move a question to another topic of the same course, or (target_topic_id = null) to a new topic of its own."""
    target_topic_id: UUID | None = None
    new_topic_title: str | None = Field(default=None, min_length=2, max_length=200)


class RepeatedUnlockRequest(BaseModel):
    telegram_id: int


class RepeatedUnlockResponse(BaseModel):
    telegram_id: int
    most_repeated_unlocked: bool
    message: str


class MostRepeatedStats(BaseModel):
    topics: int
    repeated_topics: int
    hidden_topics: int
    courses_with_repeats: int
    unlocked_students: int
    pending_addon_payments: int
    by_department: dict[str, int]
