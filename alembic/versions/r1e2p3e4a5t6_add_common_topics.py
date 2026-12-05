"""add common_topics (Most Repeated: Department -> Course -> repeated topics)

common_topics: one topic (same idea asked with different words) inside one course, with how often it was asked.
common_topic_questions: link table topic -> its real exam questions. A question is in at most one topic.
Filled from data/common_topics/topics.json by scripts/import_common_topics.py.

Revision ID: r1e2p3e4a5t6
Revises: q1p2a3y4e5v6
Create Date: 2026-12-05 12:00:00.000000+00:00
"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "r1e2p3e4a5t6"
down_revision: Union[str, None] = "q1p2a3y4e5v6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE common_topics (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            department_id uuid NOT NULL REFERENCES departments(id) ON DELETE CASCADE,
            course_id     uuid NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
            title         text NOT NULL CHECK (length(title) > 0),
            summary       text NOT NULL DEFAULT '',
            question_count smallint NOT NULL CHECK (question_count > 0),   -- questions in this topic
            exam_count    smallint NOT NULL CHECK (exam_count >= 0),       -- different exam sittings it came in
            exams         text[] NOT NULL DEFAULT '{}',                    -- e.g. {"2015 Hamle","2017 Tir"}
            rank          smallint NOT NULL CHECK (rank > 0),              -- 1 = most repeated in its course
            sure          boolean NOT NULL DEFAULT true,
            is_active     boolean NOT NULL DEFAULT true,
            created_at    timestamptz NOT NULL DEFAULT now(),
            updated_at    timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX ix_common_topics_course_rank ON common_topics (course_id, rank) WHERE is_active;
        CREATE INDEX ix_common_topics_department ON common_topics (department_id) WHERE is_active;

        CREATE TABLE common_topic_questions (
            topic_id    uuid NOT NULL REFERENCES common_topics(id) ON DELETE CASCADE,
            question_id uuid NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
            PRIMARY KEY (topic_id, question_id),
            CONSTRAINT uq_common_topic_questions_question UNIQUE (question_id)
        );

        ALTER TABLE common_topics ENABLE ROW LEVEL SECURITY;
        ALTER TABLE common_topic_questions ENABLE ROW LEVEL SECURITY;
    """)


def downgrade() -> None:
    op.execute("""
        DROP TABLE IF EXISTS common_topic_questions;
        DROP TABLE IF EXISTS common_topics;
    """)
