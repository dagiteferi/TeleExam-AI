from __future__ import annotations

import datetime
import uuid

from sqlalchemy import ARRAY, Boolean, Column, DateTime, ForeignKey, SmallInteger, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID

from app.db.postgres import Base


class CommonTopic(Base):
    """One "most repeated" topic: the same idea asked again and again (in different words) in one course.

    Filled by scripts/import_common_topics.py; admins can rename, hide or regroup topics afterwards.
    """
    __tablename__ = "common_topics"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    department_id = Column(UUID(as_uuid=True), ForeignKey("departments.id", ondelete="CASCADE"), nullable=False)
    course_id = Column(UUID(as_uuid=True), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    title = Column(Text, nullable=False)
    summary = Column(Text, nullable=False, default="")
    question_count = Column(SmallInteger, nullable=False)   # questions in this topic
    exam_count = Column(SmallInteger, nullable=False)       # different exam sittings it came in
    exams = Column(ARRAY(Text), nullable=False, default=list)  # e.g. ["2015 Hamle", "2017 Tir"]
    rank = Column(SmallInteger, nullable=False)             # 1 = most repeated in its course
    sure = Column(Boolean, nullable=False, default=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.datetime.now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=datetime.datetime.now,
                        onupdate=datetime.datetime.now)


class CommonTopicQuestion(Base):
    """Link table: which real exam questions belong to a topic. A question is in at most one topic."""
    __tablename__ = "common_topic_questions"

    topic_id = Column(UUID(as_uuid=True), ForeignKey("common_topics.id", ondelete="CASCADE"), primary_key=True)
    question_id = Column(UUID(as_uuid=True), ForeignKey("questions.id", ondelete="CASCADE"), primary_key=True)

    __table_args__ = (UniqueConstraint("question_id", name="uq_common_topic_questions_question"),)
