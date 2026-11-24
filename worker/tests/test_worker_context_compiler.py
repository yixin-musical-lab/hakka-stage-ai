import hashlib
import json
import unittest
from datetime import date
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.main import _process_rehearsal_review_task
from app.models import AiTask, RehearsalIssueLedger, RehearsalReview

from app.context_compiler import ContextCompiler, build_entity_registry, compile_messages, project_scene_slice


class ContextCompilerTests(unittest.TestCase):
    def setUp(self):
        self.script = {"title": "山歌", "characters": [], "acts": [], "performance_slots": []}
        for index in range(8):
            name, role = f"第{index+1}幕：茶山{index+1}", f"角色{index+1}"
            self.script["characters"].append({"name": role, "role_type": "领唱", "personality": "完整角色介绍"*25})
            self.script["acts"].append({"name": name, "duration_minutes": 3, "story_outline": "长篇背景"*100,
                                        "narrator_text": "换场", "dialogues": [{"role_name": role, "line": "山歌对唱"*64},
                                                                            {"role_name": "全体", "line": "应答"}]})
            self.script["performance_slots"].append({"act_name": name, "slot_type": "合唱", "description": role})
        self.registry = build_entity_registry({"age_group": "8-10", "actor_count": 16, "duration_minutes": 24,
                                               "forbidden_content": "禁止托举"}, self.script, "教室")
        self.scene = project_scene_slice(self.script, act_index=1, target_roles=["角色2"],
            fusion_content={"related_scene": "第2幕", "segments": [{"segment_no": "S1", "singing_roles": ["角色2"],
                            "safety_note": "原地"}, {"segment_no": "S2", "singing_roles": ["角色1"]}]},
            role_training_content={"role_tasks": [{"role_name": "角色2"}, {"role_name": "角色1"}]})

    def test_registry_and_scene_projection(self):
        self.assertEqual(len(self.registry["acts"]), 8)
        self.assertEqual(self.registry["characters"][0], {"name": "角色1", "role_type": "领唱"})
        self.assertEqual(self.registry["stage_space"], "教室")
        self.assertEqual(self.registry["forbidden_content"], "禁止托举")
        self.assertEqual([a["name"] for a in self.scene["acts"]], ["第2幕：茶山2"])
        self.assertEqual([line["role_name"] for line in self.scene["acts"][0]["dialogues"]], ["角色2"])
        self.assertEqual([s["segment_no"] for s in self.scene["fusion_segments"]], ["S1"])
        self.assertEqual([s["act_name"] for s in self.scene["performance_slots"]], ["第2幕：茶山2"])
        self.assertEqual(self.scene["role_tasks"], [{"role_name": "角色2"}])
        self.assertFalse(project_scene_slice(self.script, related_scene="缺失幕次")["acts"])
        self.assertEqual(len(project_scene_slice(self.script, target_roles=["角色1"])["acts"]), 1)

    def test_cached_prefix_stable_and_compression_measured_in_bytes(self):
        args = dict(static_system_prompt="固定规范", entity_registry=self.registry, scene_slice=self.scene,
                    preferences=[{"preference_key": str(i), "confidence": c, "rule_text": "听拍"}
                                 for i, c in enumerate([0.1, 0.55, 0.75, 0.85, 0.95])],
                    active_issues=[{"issue_code": "ISS-01", "status": "RESOLVED"},
                                   {"issue_code": "ISS-02", "status": "OPEN", "summary": "换位慢"}],
                    rag_hits=[{"chunk_code": "SF-010", "content": "原地伸臂试距"}], raw_baseline_payload=self.script)
        first = ContextCompiler.compile_messages(**args, tool_schemas=[{"name": "查幕", "type": "function"}])
        second = compile_messages(**{**args, "scene_slice": {"acts": []}}, tool_schemas=[{"type": "function", "name": "查幕"}])
        messages = first["messages"]
        metrics = first["context_metrics"]
        self.assertEqual([m["role"] for m in messages], ["system", "user", "user"])
        self.assertEqual(messages[:2], second["messages"][:2])
        self.assertEqual(metrics["static_prefix_sha256"], hashlib.sha256(messages[0]["content"].encode()).hexdigest())
        self.assertEqual(metrics["static_prefix_sha256"], second["context_metrics"]["static_prefix_sha256"])
        self.assertEqual(metrics["active_preference_keys"], ["4", "3", "2"])
        self.assertEqual(metrics["active_issue_codes"], ["ISS-02"])
        self.assertEqual(metrics["rag_chunk_codes"], ["SF-010"])
        self.assertIn("[SF-010]", messages[2]["content"])
        expected_bytes = len(json.dumps(messages, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())
        self.assertEqual(metrics["compiled_bytes"], expected_bytes)
        self.assertAlmostEqual(metrics["compression_ratio"], 1 - expected_bytes / metrics["raw_bytes"])
        self.assertGreaterEqual(metrics["compression_ratio"], 0.45)

    def test_budget_counts_escaped_characters_and_only_reports_delivered_evidence(self):
        for budget in (0, 1, 2, 16, 55, 240, 6000):
            with self.subTest(budget=budget):
                out = compile_messages(static_system_prompt="静态", entity_registry=self.registry,
                                       scene_slice={"acts": [{"line": '唱"\\\n'*5000}]}, max_dynamic_chars=budget,
                                       rag_hits=[{"chunk_code": "HK-001", "content": "甲"*300},
                                                 {"chunk_code": "SF-001", "content": "留出通道"}])
                body, metrics = out["messages"][2]["content"], out["context_metrics"]
                self.assertLessEqual(len(body), budget)
                self.assertTrue(metrics["truncated"])
                data = json.loads(body) if body else {}
                blocks = data.get("rag_hits", [])
                self.assertEqual(metrics["rag_chunk_codes"], [s[1:7] for s in blocks])


class WorkerLedgerIntegrationTests(unittest.TestCase):
    def test_generation_and_retry_keep_confirmed_issue_evidence(self):
        engine = create_engine("sqlite+pysqlite:///:memory:")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        with sessions.begin() as db:
            review = RehearsalReview(project_id=uuid4(), script_id=uuid4(), event_date=date(2026, 11, 1),
                                     rehearsal_content="第二幕", observation_notes="换位慢", next_goal="到位")
            db.add(review)
            db.flush()
            task = AiTask(business_id=review.id, task_type="rehearsal_review.generate", input_snapshot={})
            db.add(task)
            db.flush()
        payload = {"task_id": str(task.id), "rehearsal_review_id": str(review.id)}
        draft = {"title": "初稿", "issues": [{"category": "队形", "observation": "领唱换位慢", "priority": "high"}]}
        llm = Mock()
        llm.generate_rehearsal_review.return_value = (draft, {"prompt_version": "mock"})
        with patch("app.main.SessionLocal", sessions):
            _process_rehearsal_review_task(payload, llm)
            with sessions.begin() as db:
                issue = db.scalars(select(RehearsalIssueLedger)).one()
                self.assertEqual((issue.issue_code, issue.occurrence_count), ("ISS-01", 1))
                db.get(RehearsalReview, review.id).edited_content = {"title": "人工确认", "issues": []}
            _process_rehearsal_review_task(payload, llm)
        with sessions() as db:
            record = db.get(RehearsalReview, review.id)
            self.assertEqual((record.status, record.title), ("reviewed", "人工确认"))
            self.assertEqual(db.scalars(select(RehearsalIssueLedger)).all(), [])
            self.assertEqual(db.get(AiTask, task.id).status, "SUCCESS")
