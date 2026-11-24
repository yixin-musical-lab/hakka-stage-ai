import asyncio
import json
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user
from app.core.database import Base, get_db
from app.main import app
from app.models import (
    AgentRun, AgentStepLedger, AiTask, ArtifactEditMetric, LessonPlan, MusicalFusionPlan,
    MusicalScript, RehearsalReview, RoleTrainingPlan, SongAdaptation,
)
from app.services.harness_metrics_service import calculate_retention
from tests.test_lesson_plan import valid_lesson_content
from tests.test_musical_fusion import valid_content as fusion_content
from tests.test_rehearsal_review import valid_content as review_content
from tests.test_role_training import valid_content as training_content


OVERVIEW = "/api/harness/metrics/overview"


def request(method, path, body=None, trace_id=None):
    """驱动真实 ASGI 中间件、鉴权、Pydantic 校验及响应写出，只替换外部数据库与 Redis。"""

    messages = []
    headers = [(b"content-type", b"application/json")]
    if trace_id is not None:
        headers.append((b"x-trace-id", trace_id.encode("ascii")))

    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {"type": "http", "method": method, "path": path, "headers": headers, "query_string": b"",
             "scheme": "http", "http_version": "1.1", "server": ("test", 80), "root_path": ""}
    asyncio.run(app(scope, receive, send))
    start, *chunks = messages
    return start["status"], dict(start["headers"]), json.loads(b"".join(chunk["body"] for chunk in chunks))


class HarnessFoundationTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite+pysqlite:///:memory:", poolclass=StaticPool,
                               connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.assertIn("ix_ai_tasks_trace_id", {i["name"] for i in inspect(engine).get_indexes("ai_tasks")})
        self.sessions = sessionmaker(engine, expire_on_commit=False)
        self.editor = uuid4()

        def session_override():
            with self.sessions() as db:
                yield db

        self.overrides = {get_db: session_override, get_current_user: lambda: SimpleNamespace(id=self.editor)}
        self.enterContext(patch.dict(app.dependency_overrides, self.overrides))

    def test_generation_persists_and_queues_same_trace_as_response(self):
        form = {"dance_style": "山歌舞", "theme": "乡土", "age_group": "8岁", "duration_minutes": 40,
                "student_count": 10, "learning_level": "入门", "course_style": "律动", "teaching_goal": "学会节奏配合"}
        for incoming in ("course-request-01", None, "a" * 65):
            with self.subTest(incoming=incoming), patch("redis.Redis.from_url") as client:
                status, headers, response = request("POST", "/api/lesson-plans/generate", form, incoming)
                self.assertEqual(status, 202, response)
                queue, raw = client.return_value.rpush.call_args.args
                self.assertEqual(queue, "ai:lesson_plan")
                trace = headers[b"x-trace-id"].decode()
                if incoming == "course-request-01":
                    self.assertEqual(trace, incoming)
                else:
                    self.assertRegex(trace, "^[a-f0-9]{32}$")
                payload = json.loads(raw)
                self.assertEqual((payload["task_id"], payload["trace_id"]), (response["task_id"], trace))
                with self.sessions() as db:
                    self.assertEqual(db.get(AiTask, UUID(response["task_id"])).trace_id, trace)

    def test_distance_counts_unicode_add_remove_replace_and_ignores_object_key_order(self):
        for left, right, expected in [
            ({}, {}, (1.0, 0, [])),
            ({"词": "山歌"}, {"词": "童歌"}, (0.5, 1, ["词"])),
            ({"a": "甲", "b": "乙"}, {"a": "甲"}, (0.5, 1, ["b"])),
            ({}, {"a": "歌"}, (0.0, 1, ["a"])),
            ({"a": "山歌"}, {"a": ""}, (0.0, 2, ["a"])),
            ({"a": {"x": 2, "y": [1]}}, {"a": {"y": [1], "x": 2}}, (1.0, 0, [])),
            ({"a": "kitten"}, {"a": "sitting"}, (1 - 3 / 7, 3, ["a"])),
            ({"a": "舞" * 100}, {"a": "舞" * 99 + "曲"}, (0.99, 1, ["a"])),
        ]:
            with self.subTest(left=left, right=right):
                self.assertEqual(calculate_retention(left, right), expected)

    def test_six_put_routes_upsert_latest_edits_and_attribute_source(self):
        project_id, script_id = uuid4(), uuid4()
        project = {"project_id": project_id, "script_id": script_id}
        cases = [
            ("lesson_plan", "lesson-plans", LessonPlan(course_id=uuid4()), valid_lesson_content()),
            ("musical_script", "musical-scripts", MusicalScript(id=script_id, project_id=project_id),
             {"title": "山歌", "synopsis": "序幕", "acts": [], "characters": [], "performance_slots": [], "director_notes": []}),
            ("song_adaptation", "song-adaptations", SongAdaptation(**project, lyrics_text="歌词", music_structure="副歌", adaptation_goal="合唱"),
             {"title": "唱段", "source_song": "山歌", "related_scene": "序幕", "adaptation_goal": "合唱",
              "sections": [], "dance_interludes": [], "review_notes": []}),
            ("musical_fusion", "musical-fusion-plans", MusicalFusionPlan(**project, actor_count=12, related_scene="序幕",
              stage_space="教室", fusion_goal="合唱群舞"), fusion_content()),
            ("role_training", "role-training-plans", RoleTrainingPlan(**project, rehearsal_days=1,
              session_minutes=40, training_focus="节奏"), training_content()),
            ("rehearsal_review", "rehearsal-reviews", RehearsalReview(**project, event_date=date.today(),
              rehearsal_content="群舞", observation_notes="配合良好", next_goal="完善收尾"), review_content()),
        ]
        now = datetime.utcnow()
        for kind, resource, record, draft in cases:
            with self.subTest(module=kind):
                with self.sessions.begin() as db:
                    record.content = draft
                    record.raw_model_info = {"prompt_version": f"{kind}_v2"}
                    db.add(record)
                    db.flush()
                    for status, trace, offset in [("SUCCESS", "old", -1), ("SUCCESS", "source", 0), ("FAILED", "failed", 1)]:
                        task_type = "lesson_plan.variant.generate" if kind == "lesson_plan" else f"{kind}.generate"
                        db.add(AiTask(business_id=record.id, task_type=task_type, input_snapshot={}, status=status,
                                      trace_id=trace, finished_at=now + timedelta(seconds=offset)))
                path = f"/api/{resource}/{record.id}"
                for title in (draft["title"], draft["title"] + "新", draft["title"] + "新"):
                    code, _, response = request("PUT", path, {"edited_content": {**draft, "title": title}}, "edit")
                    self.assertEqual(code, 200, response)
                    self.assertEqual(response["content"]["title"], draft["title"])
                    self.assertEqual(response["edited_content"]["title"], title)
                    with self.sessions() as db:
                        metric = db.scalars(select(ArtifactEditMetric).where(ArtifactEditMetric.artifact_id == record.id)).one()
                        self.assertEqual((metric.trace_id, metric.prompt_version, metric.editor_identifier),
                                         ("source", f"{kind}_v2", str(self.editor)))
                        changed = title != draft["title"]
                        self.assertEqual(metric.modified_fields, ["title"] if changed else [])
                        self.assertEqual(metric.char_diff_count, int(changed))
        _, _, overview = request("GET", OVERVIEW)
        self.assertEqual(overview["total_metrics"], 6)
        self.assertEqual({m["artifact_type"] for m in overview["by_module"]}, {case[0] for case in cases})
        self.assertEqual(overview["top_modified_fields"], [{"field": "title", "count": 6}])
        self.assertAlmostEqual(overview["overall_retention_rate"],
                               sum(m["average_retention_rate"] for m in overview["by_module"]) / 6)

    def test_no_ai_draft_is_excluded_even_after_repeated_manual_saves(self):
        with self.sessions.begin() as db:
            record = LessonPlan(course_id=uuid4())
            db.add(record)
            db.flush()
        for _ in range(2):
            code, _, _ = request("PUT", f"/api/lesson-plans/{record.id}", {"edited_content": valid_lesson_content()})
            self.assertEqual(code, 200)
        _, _, overview = request("GET", OVERVIEW)
        self.assertEqual(overview["total_metrics"], 0)
        self.assertIsNone(overview["overall_retention_rate"])
        self.assertEqual(overview["token_usage"]["cache_hit_rate"], 0)

    def test_overview_auth_openapi_and_token_totals_without_double_counting(self):
        operation = app.openapi()["paths"][OVERVIEW]["get"]
        self.assertIn("用量", operation["summary"])
        self.assertIn({"BearerAuth": []}, operation["security"])
        del app.dependency_overrides[get_current_user]
        status, headers, _ = request("GET", OVERVIEW, trace_id="denied")
        self.assertEqual((status, headers[b"x-trace-id"]), (401, b"denied"))
        app.dependency_overrides.update(self.overrides)
        with self.sessions.begin() as db:
            task = AiTask(task_type="project_bootstrap", business_id=uuid4(), input_snapshot={})
            db.add(task)
            db.flush()
            run = AgentRun(task_id=task.id, trace_id="run", mode="project_bootstrap", created_by="teacher",
                           status="SUCCEEDED", usage_summary={"prompt_tokens": 100})
            db.add(run)
            db.flush()
            for index, tokens in enumerate([40, 60]):
                db.add(AgentStepLedger(run_id=run.id, step_index=index, step_key=str(index), step_type="LLM_GENERATE",
                                       status="COMPLETED", prompt_tokens=tokens, completion_tokens=2, cached_tokens=10))
        status, _, overview = request("GET", OVERVIEW)
        self.assertEqual(status, 200)
        self.assertEqual(overview["run_status_counts"], {"SUCCEEDED": 1})
        self.assertEqual(overview["token_usage"],
                         {"prompt_tokens": 100, "completion_tokens": 4, "cached_tokens": 20, "cache_hit_rate": 0.2})


if __name__ == "__main__":
    unittest.main()
