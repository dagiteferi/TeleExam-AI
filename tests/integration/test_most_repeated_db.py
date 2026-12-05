"""Most Repeated service against a real Postgres (local only).

    MOST_REPEATED_TEST_DB=postgresql+asyncpg://postgres:test@127.0.0.1:55432/exit_test pytest tests/integration

The database must already be migrated to head (alembic upgrade head). Every test runs in one
transaction that is rolled back, so the database is left unchanged.
"""
import hashlib
import os
import uuid
from urllib.parse import urlparse

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import create_async_engine

from app.models.common_topic import CommonTopic, CommonTopicQuestion
from app.models.course import Course
from app.models.department import Department
from app.models.past_exam import PastExam, PastExamQuestion
from app.models.question import Question
from app.models.topic import Topic
from app.models.user import User
from app.schemas.most_repeated import MostRepeatedRules, MostRepeatedRulesUpdate
from app.services import most_repeated_service as mr
from app.services.access_service import AccessService

DB_URL = os.environ.get("MOST_REPEATED_TEST_DB")
pytestmark = [
    pytest.mark.skipif(not DB_URL, reason="set MOST_REPEATED_TEST_DB to a local test database"),
    pytest.mark.asyncio(loop_scope="module"),
]
if DB_URL and urlparse(DB_URL).hostname not in ("127.0.0.1", "localhost"):
    raise RuntimeError("These tests only run against a local database")


@pytest_asyncio.fixture(loop_scope="module")
async def conn():
    engine = create_async_engine(DB_URL)
    async with engine.connect() as c:
        trans = await c.begin()
        mr.clear_rules_cache()
        yield c
        await trans.rollback()
    await engine.dispose()
    mr.clear_rules_cache()


async def _add(conn, model, **values):
    values.setdefault("id", uuid.uuid4())
    await conn.execute(insert(model).values(**values))
    return values["id"]


async def _world(conn):
    """Department D: course C with 3 repeated topics (+1 single-exam topic). Department E: course X."""
    w = {"d": await _add(conn, Department, code=f"d-{uuid.uuid4()}", name="Dept D"),
         "e": await _add(conn, Department, code=f"e-{uuid.uuid4()}", name="Dept E")}
    w["c"] = await _add(conn, Course, department_id=w["d"], code="c", name="Course C")
    w["x"] = await _add(conn, Course, department_id=w["e"], code="x", name="Course X")
    old_topic = await _add(conn, Topic, course_id=w["c"], code="general", name="General")
    exams = {name: await _add(conn, PastExam, department_id=w["d"], course_id=w["c"], year=int(name[:4]),
                              semester=name[5:]) for name in ("2015 hamle", "2016 sene", "2017 tir")}

    async def question(*sittings):
        qid = await _add(conn, Question, course_id=w["c"], topic_id=old_topic, prompt=f"Q {uuid.uuid4()}",
                         choice_a="a", choice_b="b", choice_c="c", choice_d="d", correct_choice="A",
                         content_hash=hashlib.sha256(uuid.uuid4().bytes).digest())
        for s in sittings:
            await conn.execute(insert(PastExamQuestion).values(past_exam_id=exams[s], question_id=qid))
        return qid

    async def topic(title, rank, exam_count, questions):
        tid = await _add(conn, CommonTopic, department_id=w["d"], course_id=w["c"], title=title, summary="s",
                         question_count=len(questions), exam_count=exam_count, exams=[], rank=rank)
        for q in questions:
            await conn.execute(insert(CommonTopicQuestion).values(topic_id=tid, question_id=q))
        return tid

    w["q1"] = [await question("2015 hamle"), await question("2016 sene"), await question("2017 tir")]
    w["t1"] = await topic("Top topic", 1, 3, w["q1"])
    w["t2"] = await topic("Second topic", 2, 2, [await question("2015 hamle"), await question("2016 sene")])
    w["t3"] = await topic("Third topic", 3, 2, [await question("2016 sene"), await question("2017 tir")])
    w["single"] = await topic("Asked once", 4, 1, [await question("2017 tir")])

    # A second course with fewer repeated topics: it comes second in the course order.
    w["c2"] = await _add(conn, Course, department_id=w["d"], code="c2", name="Course C2")
    old_topic2 = await _add(conn, Topic, course_id=w["c2"], code="general", name="General")
    q_a = await _add(conn, Question, course_id=w["c2"], topic_id=old_topic2, prompt=f"Q {uuid.uuid4()}",
                     choice_a="a", choice_b="b", choice_c="c", choice_d="d", correct_choice="A",
                     content_hash=hashlib.sha256(uuid.uuid4().bytes).digest())
    q_b = await _add(conn, Question, course_id=w["c2"], topic_id=old_topic2, prompt=f"Q {uuid.uuid4()}",
                     choice_a="a", choice_b="b", choice_c="c", choice_d="d", correct_choice="A",
                     content_hash=hashlib.sha256(uuid.uuid4().bytes).digest())
    w["c2_topic"] = await _add(conn, CommonTopic, department_id=w["d"], course_id=w["c2"], title="C2 topic",
                               summary="s", question_count=2, exam_count=2, exams=[], rank=1)
    for q in (q_a, q_b):
        await conn.execute(insert(CommonTopicQuestion).values(topic_id=w["c2_topic"], question_id=q))

    async def student(**flags):
        tg = int(uuid.uuid4().int % 10**12)
        await _add(conn, User, telegram_id=tg, invite_code=uuid.uuid4(), department_id=flags.pop("dept", w["d"]),
                   **flags)
        return await AccessService.get_by_telegram_id(conn, tg)

    w["free"] = await student()
    w["pro"] = await student(is_pro=True)
    w["all"] = await student(is_pro=True, most_repeated_unlocked=True)
    w["other"] = await student(dept=w["e"])
    await mr.update_rules(conn, MostRepeatedRules(free_courses=1, pro_courses=2, free_per_course=1, pro_per_course=2,
                                                  addon_price_birr=150))
    return w


async def test_courses_and_topics_follow_the_plan(conn):
    w = await _world(conn)
    courses = await mr.student_courses(conn, w["free"])
    assert [(c.name, c.repeated_topics, c.open_topics, c.locked) for c in courses.courses] == [
        ("Course C", 3, 1, False), ("Course C2", 1, 0, True)]                # free: 1 course open
    assert courses.department == "Dept D" and courses.access.tier == "free" and courses.access.courses == 1
    pro_courses = await mr.student_courses(conn, w["pro"])
    assert [c.locked for c in pro_courses.courses] == [False, False]      # PRO: 2 courses open

    free = await mr.student_topics(conn, w["free"], w["c"])
    assert [(t.title, t.locked) for t in free.topics] == [("Top topic", False), (None, True), (None, True)]
    assert free.topics[1].topic_id is None and free.topics[1].question_count == 2   # counts shown, name hidden

    pro = await mr.student_topics(conn, w["pro"], w["c"])
    assert [t.locked for t in pro.topics] == [False, False, True] and pro.access.unlock.next == "addon"
    everything = await mr.student_topics(conn, w["all"], w["c"])
    assert [t.title for t in everything.topics] == ["Top topic", "Second topic", "Third topic"]


async def test_practice_respects_limits_and_department(conn):
    w = await _world(conn)
    title, ids = await mr.open_topic_questions(conn, w["free"], w["t1"])
    assert title == "Top topic" and sorted(ids) == sorted(w["q1"])
    with pytest.raises(HTTPException) as locked:
        await mr.open_topic_questions(conn, w["free"], w["t2"])
    assert locked.value.detail["error"]["code"] == "most_repeated_locked"
    assert locked.value.detail["error"]["unlock"]["next"] == "pro"
    assert (await mr.open_topic_questions(conn, w["pro"], w["t2"]))[0] == "Second topic"
    assert (await mr.open_topic_questions(conn, w["all"], w["t3"]))[0] == "Third topic"
    for user, topic, code in [(w["other"], w["t1"], "course_not_found"), (w["all"], w["single"], "topic_not_found")]:
        with pytest.raises(HTTPException) as err:
            await mr.open_topic_questions(conn, user, topic)
        assert err.value.detail["error"]["code"] == code


async def test_menu_can_be_switched_off(conn):
    w = await _world(conn)
    await mr.update_rules(conn, MostRepeatedRulesUpdate(enabled=False))
    with pytest.raises(HTTPException) as err:
        await mr.student_courses(conn, w["pro"])
    assert err.value.detail["error"]["code"] == "most_repeated_off"
    rules = await mr.get_rules(conn)
    assert rules.enabled is False and rules.pro_per_course == 2            # partial update keeps the rest


async def test_admin_move_question_recounts_both_topics(conn):
    w = await _world(conn)
    moved = w["q1"][2]                                                     # the 2017 Tir question of "Top topic"
    result = await mr.admin_move_question(conn, w["t1"], moved, None, "Its own idea")
    source = await mr.admin_topic_detail(conn, w["t1"])
    assert (source.question_count, source.exam_count, source.exams) == (2, 2, ["2015 Hamle", "2016 Sene"])
    target = await mr.admin_topic_detail(conn, uuid.UUID(result["to_topic_id"]))
    assert (target.title, target.question_count, target.exams, target.repeated) == ("Its own idea", 1, ["2017 Tir"], False)

    # moving the last question out of a topic removes the empty topic
    await mr.admin_move_question(conn, uuid.UUID(result["to_topic_id"]), moved, w["t1"], None)
    assert await conn.scalar(select(CommonTopic.id).where(CommonTopic.id == uuid.UUID(result["to_topic_id"]))) is None
    with pytest.raises(HTTPException):
        await mr.admin_move_question(conn, w["t1"], moved, w["t1"], None)    # same topic is not allowed


async def test_admin_hide_unlock_and_stats(conn):
    w = await _world(conn)
    from app.schemas.most_repeated import AdminTopicUpdate
    await mr.admin_update_topic(conn, w["t1"], AdminTopicUpdate(is_active=False, title="Renamed"))
    free = await mr.student_topics(conn, w["free"], w["c"])
    assert [t.title for t in free.topics if not t.locked] == ["Second topic"]   # hidden topic is skipped

    tg = await conn.scalar(select(User.telegram_id).where(User.id == (await conn.scalar(
        select(User.id).where(User.is_pro, ~User.most_repeated_unlocked).limit(1)))))
    assert await mr.admin_set_unlock(conn, tg, True)
    assert (await AccessService.get_by_telegram_id(conn, tg)).most_repeated_unlocked
    assert not await mr.admin_set_unlock(conn, 1, True)                    # unknown user

    listed = await mr.admin_list_topics(conn, course_id=w["c"], repeated_only=False)
    assert {t.title for t in listed} == {"Renamed", "Second topic", "Third topic", "Asked once"}
    stats = await mr.admin_stats(conn)
    assert stats.hidden_topics >= 1 and stats.by_department.get("Dept D") == 3   # Second, Third + C2 topic


async def test_addon_can_only_be_given_to_pro(conn):
    await _world(conn)
    free_tg = await conn.scalar(select(User.telegram_id).where(~User.is_pro, ~User.is_full_access).limit(1))
    with pytest.raises(HTTPException) as err:
        await mr.admin_set_unlock(conn, free_tg, True)
    assert err.value.detail["error"]["code"] == "pro_required"
    assert await mr.admin_set_unlock(conn, free_tg, False)                 # removing is always allowed


async def test_locked_course_blocks_topics_and_practice(conn):
    w = await _world(conn)
    for call in (mr.student_topics(conn, w["free"], w["c2"]), mr.open_topic_questions(conn, w["free"], w["c2_topic"])):
        with pytest.raises(HTTPException) as err:
            await call
        assert err.value.detail["error"]["code"] == "most_repeated_locked"
        assert err.value.detail["error"]["unlock"]["next"] == "pro"
    assert (await mr.open_topic_questions(conn, w["pro"], w["c2_topic"]))[0] == "C2 topic"
    await mr.update_rules(conn, MostRepeatedRulesUpdate(pro_courses=1))
    with pytest.raises(HTTPException) as err:
        await mr.student_topics(conn, w["pro"], w["c2"])
    assert err.value.detail["error"]["unlock"]["next"] == "addon"         # PRO is told about the add-on
    assert (await mr.student_topics(conn, w["all"], w["c2"])).topics[0].title == "C2 topic"
