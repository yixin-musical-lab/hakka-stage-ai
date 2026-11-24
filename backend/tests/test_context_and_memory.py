import copy
import json
import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user
from app.context_compiler import build_entity_registry, compile_messages, project_scene_slice
from app.core.database import Base, get_db
from app.main import app
from app.models import LessonPlan, MusicalProject, RehearsalReview
from app.services.memory_service import extract_teacher_preferences, get_active_preferences, sync_rehearsal_issue_ledger
from tests.test_harness_foundation import request as put_request
from tests.test_hybrid_rag import request
from tests.test_lesson_plan import valid_lesson_content
from tests.test_rehearsal_review import valid_content as valid_review


class MemoryTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite+pysqlite:///:memory:", poolclass=StaticPool,
                               connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(engine, expire_on_commit=False, autoflush=False)
        self.editor = uuid4()

        def session_override():
            with self.sessions() as db:
                yield db

        self.enterContext(patch.dict(app.dependency_overrides, {get_db: session_override,
                               get_current_user: lambda: SimpleNamespace(id=self.editor)}))
        with self.sessions.begin() as db:
            self.project = MusicalProject(title="茶山", theme="山歌", actor_count=8, duration_minutes=12,
                                          age_group="8-10", style_requirements="轻快")
            db.add(self.project)

    def test_teacher_puts_count_distinct_artifacts_and_retract_reverted_evidence(self):
        draft = valid_lesson_content()
        edited = copy.deepcopy(draft)
        edited["warmup"][0]["duration_minutes"] += 8
        edited["common_mistakes"].append("检查伸臂间距，保持通道畅通。")
        with self.sessions.begin() as db:
            plans = [LessonPlan(course_id=uuid4(), content=draft, raw_model_info={"prompt_version":"v1"}) for _ in range(2)]
            db.add_all(plans)
        for index in (0, 0, 1, 1):
            code, _, response = put_request("PUT", f"/api/lesson-plans/{plans[index].id}", {"edited_content": edited})
            self.assertEqual(code, 200, response)
        with self.sessions() as db:
            prefs = get_active_preferences(db, str(self.editor), "lesson_plan")
            self.assertEqual({p.preference_key for p in prefs}, {"duration_pacing_preference", "safety_conservativeness_preference"})
            for p in prefs:
                self.assertEqual((p.evidence_count, p.confidence), (2, 0.5775))
                self.assertEqual({s["artifact_id"] for s in p.sample_diffs}, {str(r.id) for r in plans})
        code, _, _ = put_request("PUT", f"/api/lesson-plans/{plans[0].id}", {"edited_content": draft})
        self.assertEqual(code, 200)
        status, memories = request("GET", "/api/memories/preferences?scope=lesson_plan")
        self.assertEqual(status, 200)
        self.assertTrue(all((m["evidence_count"], m["confidence"]) == (1, 0.35) for m in memories))
        self.assertEqual(len(memories), 2)
        with self.sessions() as db:
            self.assertEqual(get_active_preferences(db, str(self.editor), "lesson_plan"), [])

    def test_ast_diffs_thresholds_all_scopes_and_teacher_isolation(self):
        draft = {"acts": [{"name":"序幕", "duration_minutes":10, "dialogues":[{"line":"甲乙丙丁"}]}],
                 "director_notes": ["安排空中托举"]}
        edited = {"acts": [{"name":"序幕", "duration_minutes":8, "dialogues":[{"line":"甲乙丙"}]}],
                  "director_notes": ["两组先核对落点"]}
        with self.sessions.begin() as db:
            for _ in range(8):
                extract_teacher_preferences(db, str(self.editor), "musical_script", draft, edited, artifact_id=uuid4())
            extract_teacher_preferences(db, "另一位教师", "rehearsal_review",
                {"next_rehearsal_plan":{"teacher_checkpoints":[]}}, {"next_rehearsal_plan":{"teacher_checkpoints":["到位"]}},
                artifact_id=uuid4())
            rows = get_active_preferences(db, str(self.editor), "musical", limit=10)
            self.assertEqual(len(rows), 4)
            self.assertTrue(all(r.confidence == 0.95 and r.evidence_count == 8 for r in rows))
            self.assertEqual(len(get_active_preferences(db, str(self.editor), "musical")), 3)
        self.assertEqual(len(request("GET", "/api/memories/preferences")[1]), 4)
        self.assertEqual(request("GET", "/api/memories/preferences?scope=rehearsal"), (200, []))

    def test_embedded_teacher_cue_and_shortened_warning(self):
        draft = {"warmup":[{"description":"口令：向前轻轻踏步", "duration_minutes":3}],
                 "common_mistakes":["保持间距，禁止空中托举"]}
        edit = {"warmup":[{"description":"口令：轻踏步", "duration_minutes":3}],
                "common_mistakes":["保持间距"]}
        with self.sessions.begin() as db:
            extract_teacher_preferences(db, str(self.editor), "lesson_plan", draft, edit, artifact_id=uuid4())
            prefs = get_active_preferences(db, str(self.editor), "lesson_plan", min_confidence=0)
            self.assertEqual([p.preference_key for p in prefs], ["dialogue_conciseness_preference"])

    def report(self, day, summary, priority="high", praise="", target="阿月"):
        content = valid_review()
        content["issues"][0].update(category="队形", observation=summary, priority=priority, target_role_or_scene=target)
        content["highlights"] = [praise or "领唱音色清亮"]
        if not summary:
            # 确认稿仍须有一个问题，使用不同类别来检验该轮只解决有表扬依据的旧问题。
            content["issues"][0].update(category="台词", observation="阿月句尾听不清", target_role_or_scene=target)
        with self.sessions.begin() as db:
            review = RehearsalReview(project_id=self.project.id, script_id=uuid4(), event_date=date(2026, 11, 1)+timedelta(days=day),
                rehearsal_content="序幕", observation_notes="人工观察", next_goal="统一落点", content=content)
            db.add(review)
            db.flush()
            sync_rehearsal_issue_ledger(db, review, content)
        return review

    def ledger(self):
        status, data = request("GET", f"/api/projects/{self.project.id}/rehearsal-ledger")
        self.assertEqual(status, 200)
        return data

    def test_four_statuses_old_review_edit_and_idempotent_put(self):
        base = "阿月进入副歌时队形散开，停步落点偏左"
        first = self.report(0, base)
        self.assertEqual(self.ledger()["items"][0]["status"], "OPEN")
        self.report(1, base+"，已有改善", "medium")
        self.assertEqual(self.ledger()["items"][0]["status"], "IMPROVING")
        third = self.report(2, "", praise="阿月的队形转换整齐到位")
        self.assertEqual(self.ledger()["status_counts"]["RESOLVED"], 1)
        fourth = self.report(3, base)
        for _ in range(2):
            code, _, _ = put_request("PUT", f"/api/rehearsal-reviews/{fourth.id}", {"edited_content": fourth.content})
            self.assertEqual(code, 200)
        item = self.ledger()["items"][0]
        self.assertEqual((item["issue_code"], item["status"], item["occurrence_count"]), ("ISS-01", "REGRESSED", 3))
        self.assertEqual(item["first_review_id"], str(first.id))
        self.assertEqual([n["status"] for n in item["timeline"]], ["OPEN", "IMPROVING", "RESOLVED", "REGRESSED"])
        self.assertEqual(len({n["review_id"] for n in item["timeline"]}), 4)
        # 教师撤回第三轮表扬，应重新判定第四轮，不能留下失去依据的复发。
        revised = {**third.content, "highlights": ["阿月的台词清楚"]}
        self.assertEqual(put_request("PUT", f"/api/rehearsal-reviews/{third.id}", {"edited_content": revised})[0], 200)
        item = next(r for r in self.ledger()["items"] if r["issue_code"] == "ISS-01")
        self.assertEqual((item["status"], item["occurrence_count"], len(item["timeline"])), ("OPEN", 3, 3))

    def test_target_similarity_and_priority_each_affect_matching(self):
        first = self.report(0, "副歌结束时前排的停步落点偏左")
        self.report(1, "副歌结束时前排的停步落点偏左", "low")
        self.assertEqual(self.ledger()["items"][0]["status"], "IMPROVING")
        self.report(2, "副歌结束时前排的停步落点偏左", target="阿星")
        self.report(3, "衣袖遮住了引导旗", target="阿月")
        items = self.ledger()["items"]
        self.assertEqual(len(items), 3)
        self.assertEqual(sum(r["occurrence_count"] for r in items), 4)
        self.assertTrue(any(r["first_review_id"] == str(first.id) for r in items))

    def test_earlier_round_and_unrelated_praise_preserve_issue_identity(self):
        base = "副歌换位时群演落点偏左"
        self.report(1, base)
        self.report(0, base)
        items = self.ledger()["items"]
        self.assertEqual([(i["issue_code"], i["occurrence_count"]) for i in items], [("ISS-01", 2)])
        self.report(2, "", praise="阿月台词清晰，阿月队形仍散乱")
        self.assertEqual(self.ledger()["status_counts"]["RESOLVED"], 0)

    def test_openapi_bearer_and_unknown_project(self):
        self.assertEqual(request("GET", f"/api/projects/{uuid4()}/rehearsal-ledger")[0], 404)
        del app.dependency_overrides[get_current_user]
        for path in ("/api/projects/{project_id}/rehearsal-ledger", "/api/memories/preferences"):
            operation = app.openapi()["paths"][path]["get"]
            self.assertIn({"BearerAuth":[]}, operation["security"])
            self.assertTrue(any(ord(c)>127 for c in operation["summary"]))
            self.assertEqual(request("GET", path.replace("{project_id}",str(self.project.id)))[0], 401)

    def test_compiler_slices_multi_act_payload_and_emits_readable_json(self):
        script = {"acts": [{"name": str(i), "duration_minutes": 2,
                            "dialogues":[{"role_name":"主角","line":"原始对白"*300}]} for i in range(9)]}
        registry = build_entity_registry(self.project, script)
        result = compile_messages(static_system_prompt="固定指令", entity_registry=registry, raw_baseline_payload=script,
                                  scene_slice=project_scene_slice(script, act_index=3), max_dynamic_chars=300)
        self.assertGreaterEqual(result["context_metrics"]["compression_ratio"], 0.45)
        self.assertTrue(result["context_metrics"]["truncated"])
        self.assertLessEqual(len(result["messages"][2]["content"]), 300)
        self.assertEqual(json.loads(result["messages"][2]["content"])["scene_slice"]["acts"][0]["name"], "3")
