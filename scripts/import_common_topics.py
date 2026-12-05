"""Load the Most Repeated topics into common_topics + common_topic_questions.

    python -m scripts.import_common_topics --dry-run   # everything, then ROLLBACK (practice run)
    python -m scripts.import_common_topics             # the real load (one transaction, COMMIT)

Source: data/common_topics/topics.json (made by data/common_topics/topics_tool.py report).
Topics are derived data: every run REPLACES all topics (delete + insert in one transaction).
Questions are matched by their database id; department and course come from the question itself,
so a topic can never point at the wrong course. Any mismatch stops the load and nothing is saved.
"""
import argparse
import asyncio
import json
import sys
import uuid
from collections import Counter
from pathlib import Path

from sqlalchemy import text

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.db.postgres import get_engine  # noqa: E402


class Stop(Exception):
    pass


def read(path: Path) -> list[dict]:
    courses = json.loads(path.read_text(encoding="utf-8"))
    rows = []
    for c in courses:
        for t in c["topics"]:
            rows.append({"course_key": c["course"], "title": t["title"][:200], "summary": t.get("summary", "")[:600],
                         "exams": t["sittings"], "exam_count": t["sitting_count"], "rank": t["rank"],
                         "sure": bool(t.get("sure", True)), "questions": [q["id"] for q in t["questions"]]})
    return rows


async def load(rows: list[dict], dry_run: bool) -> None:
    async with get_engine().connect() as conn:
        trans = await conn.begin()
        try:
            await conn.execute(text("SET LOCAL statement_timeout = '300s'"))
            await conn.execute(text("SET LOCAL lock_timeout = '30s'"))
            ids = [q for r in rows for q in r["questions"]]
            if len(ids) != len(set(ids)):
                raise Stop("a question is in two topics")
            found = {str(r[0]): (str(r[1]), str(r[2])) for r in (await conn.execute(text("""
                SELECT q.id, q.course_id, c.department_id FROM questions q JOIN courses c ON c.id = q.course_id
                 WHERE q.id = ANY(CAST(:ids AS uuid[]))"""), {"ids": ids})).all()}
            missing = [q for q in ids if q not in found]
            if missing:
                raise Stop(f"{len(missing)} question id(s) not in the database, e.g. {missing[:3]}")
            sizes = dict((str(c), n) for c, n in (await conn.execute(text(
                "SELECT course_id, count(*) FROM questions GROUP BY course_id"))).all())
            topics, links, problems, notes = [], [], [], []
            for r in rows:
                courses = Counter(found[q] for q in r["questions"])
                if len({d for _, d in courses}) != 1:
                    problems.append(f"{r['course_key']}: topic '{r['title']}' mixes departments")
                    continue
                # Twin courses (the same course saved twice with a different spelling) end up in one file:
                # attach the topic to the twin holding most of its questions.
                (course_id, department_id), _ = max(courses.items(), key=lambda kv: (kv[1], sizes[kv[0][0]]))
                if len(courses) > 1:
                    notes.append(f"{r['course_key']}: '{r['title']}' spans {len(courses)} twin courses")
                tid = str(uuid.uuid4())
                topics.append({"id": tid, "d": department_id, "c": course_id, "title": r["title"],
                               "summary": r["summary"], "qn": len(r["questions"]), "en": r["exam_count"],
                               "exams": r["exams"], "rank": r["rank"], "sure": r["sure"]})
                links += [{"t": tid, "q": q} for q in r["questions"]]
            if problems:
                raise Stop("\n  ".join(problems[:20]))
            deleted = (await conn.execute(text("DELETE FROM common_topics"))).rowcount
            await conn.execute(text("""
                INSERT INTO common_topics (id, department_id, course_id, title, summary, question_count, exam_count,
                                           exams, rank, sure)
                VALUES (CAST(:id AS uuid), CAST(:d AS uuid), CAST(:c AS uuid), :title, :summary, :qn, :en,
                        CAST(:exams AS text[]), :rank, :sure)"""), topics)
            await conn.execute(text("""
                INSERT INTO common_topic_questions (topic_id, question_id)
                VALUES (CAST(:t AS uuid), CAST(:q AS uuid))"""), links)
            check = (await conn.execute(text("""
                SELECT (SELECT count(*) FROM common_topics),
                       (SELECT count(*) FROM common_topic_questions),
                       (SELECT count(*) FROM common_topics WHERE exam_count >= 2 AND question_count >= 2),
                       (SELECT count(*) FROM questions q WHERE q.is_active AND NOT EXISTS
                           (SELECT 1 FROM common_topic_questions x WHERE x.question_id = q.id))"""))).one()
            per_dept = Counter((await conn.execute(text("""
                SELECT d.name FROM common_topics t JOIN departments d ON d.id = t.department_id
                 WHERE t.exam_count >= 2 AND t.question_count >= 2"""))).scalars().all())
            for n in notes:
                print(f"  note: {n}")
            print(f"replaced {deleted} old topics")
            print(f"topics {check[0]}, question links {check[1]}, repeated topics {check[2]}, "
                  f"active questions without a topic {check[3]}")
            for name, n in per_dept.most_common():
                print(f"  {n:4} repeated  {name}")
            if check[0] != len(topics) or check[1] != len(links):
                raise Stop("row counts do not match the file")
            if dry_run:
                await trans.rollback()
                print("DRY RUN finished - rolled back, nothing saved.")
            else:
                await trans.commit()
                print("DONE - committed.")
        except BaseException:
            if trans.is_active:
                await trans.rollback()
            raise


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="do everything, then ROLLBACK")
    ap.add_argument("--file", default=str(ROOT / "data" / "common_topics" / "topics.json"))
    a = ap.parse_args()
    rows = read(Path(a.file))
    print(f"read {len(rows)} topics from {a.file}")
    try:
        asyncio.run(load(rows, a.dry_run))
    except Stop as e:
        sys.exit(f"STOPPED - nothing saved: {e}")


if __name__ == "__main__":
    main()
