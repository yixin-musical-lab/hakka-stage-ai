import httpx
from openai import OpenAI
import json
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.config import WorkerSettings
from app.database import Base
from app.director_agent import BOOT, DIAG, DirectorAgentRunner
from app.director_model import DirectorModel
from app.director_tools import TARGETS, ToolRegistry
from app.guardrail_engine import GuardrailEngine
from app.llm_client import LLMClient
from app.main import AI_QUEUES, DIRECTOR_AGENT_QUEUE, _dispatch_task
from app.models import (
    AgentPatchProposal,
    AgentRun,
    AgentStepLedger,
    AiTask,
    KnowledgeChunk,
    KnowledgeDocument,
    MusicalFusionPlan,
    MusicalProject,
    MusicalScript,
    RehearsalIssueLedger,
    RehearsalReview,
    RoleTrainingPlan,
    SongAdaptation,
    TeacherPreferenceMemory,
)
from app.rag.embedding import hash_vector


GOAL = dict(
    theme="杯花舞",
    duration_minutes=12,
    actor_count=8,
    age_group="6-8岁",
    stage_space="6m×8m普通教室",
    style_requirements="乡土",
    required_elements="山歌",
    forbidden_content="不用真杯",
    source_song="月光光",
    rehearsal_days=3,
    session_minutes=30,
    training_focus="节奏",
)
REVIEW = dict(
    event_date="2026-11-25",
    observation_notes="第一幕群演进场拍点偏早。",
    rehearsal_content="合排",
    related_scene="第一幕",
    strengths="主角台词清楚",
    next_goal="复核进场节奏",
)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite+pysqlite:///:memory:")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(engine, expire_on_commit=False)
        self.client = LLMClient(WorkerSettings(llm_mock_mode=True, rag_embedding_provider="mock_hash"))
        self.runner = DirectorAgentRunner(self.client, self.sessions)
        with self.sessions.begin() as db:
            for corpus, code, title in [
                ("hakka_culture", "HK-014", "杯花舞"),
                ("child_stage_safety", "SF-010", "教室安全间距"),
            ]:
                doc = KnowledgeDocument(
                    title=title,
                    corpus_type=corpus,
                    source_ref="课程资料",
                    age_band="all",
                    checksum_sha256=code.zfill(64),
                )
                db.add(doc)
                db.flush()
                db.add(
                    KnowledgeChunk(
                        document_id=doc.id,
                        chunk_code=code,
                        section_title=title,
                        keywords=title,
                        content=title,
                        embedding_json=hash_vector(title),
                    )
                )
            db.add(
                TeacherPreferenceMemory(
                    user_identifier="teacher",
                    scope="musical",
                    preference_key="short",
                    rule_text="口令简短",
                    evidence_count=2,
                    confidence=0.5775,
                )
            )

    def create(self, project=None):
        with self.sessions.begin() as db:
            run_id = uuid4()
            task = AiTask(task_type="director_agent.run", business_id=run_id, trace_id="trace", input_snapshot={})
            db.add(task)
            db.flush()
            run = AgentRun(
                id=run_id,
                task_id=task.id,
                mode="rehearsal_diagnose_patch" if project else "project_bootstrap",
                goal_input=REVIEW if project else GOAL,
                project_id=project,
                trace_id="trace",
                created_by="teacher",
            )
            db.add(run)
        return task.id, run_id

    def test_bootstrap_repair_then_diagnose_and_idempotent_write_tool(self):
        task, rid = self.create()
        original = self.runner.model.respond
        repair_inputs = []

        def inject(action, compiled, tier, inputs):
            result, usage = original(action, compiled, tier, inputs)
            if action == "musical_script":
                result["acts"][0]["duration_minutes"] += 9
                result["acts"][0]["dialogues"][0]["role_name"] = "未登记演员"
                result["acts"][0]["dialogues"][0]["stage_direction"] = "进行空中托举"
            if action == "revise":
                repair_inputs.append(json.loads(compiled["messages"][2]["content"])["scene_slice"])
            return result, usage

        with patch.object(self.runner.model, "respond", side_effect=inject):
            self.runner.run(task, rid)
        self.assertEqual(len(repair_inputs), 1)
        self.assertEqual(set(repair_inputs[0]), {"action", "fields"})
        with self.sessions() as db:
            run = db.get(AgentRun, rid)
            self.assertEqual((run.status, db.get(AiTask, task).status), ("SUCCEEDED", "SUCCESS"))
            self.assertEqual(run.guardrail_summary["repair_rounds"], 1)
            report = run.guardrail_summary["steps"]["generate_script.repair.1"]
            self.assertEqual((report["violations_before"], report["violations_after"]), (3, 0))
            steps = {
                s.step_key: s for s in db.scalars(select(AgentStepLedger).where(AgentStepLedger.run_id == rid))
            }
            self.assertTrue(set(BOOT) <= steps.keys())
            for key in BOOT:
                self.assertEqual(steps[key].status, "COMPLETED")
                self.assertEqual(steps[key].context_metrics["active_preference_keys"], ["short"])
                self.assertIn("SF-010", steps[key].context_metrics["rag_chunk_codes"])
            self.assertGreater(steps["generate_musical_fusion"].context_metrics["compression_ratio"], 0)
            project = run.project_id
            self.assertEqual(run.entity_registry["actor_count"], 8)
            script = db.scalars(select(MusicalScript)).one()
            self.assertEqual(sum(a["duration_minutes"] for a in script.content["acts"]), 12)
            for model in (MusicalScript, SongAdaptation, MusicalFusionPlan, RoleTrainingPlan):
                self.assertIsNone(db.scalars(select(model)).one().edited_content)

        dtask, drun = self.create(project)
        self.assertIn(DIRECTOR_AGENT_QUEUE, AI_QUEUES)
        with patch("app.main.SessionLocal", self.sessions):
            _dispatch_task(
                {
                    "task_type": "director_agent.run",
                    "task_id": str(dtask),
                    "run_id": str(drun),
                    "trace_id": "trace",
                },
                self.client,
            )
        with self.sessions.begin() as db:
            run = db.get(AgentRun, drun)
            self.assertEqual(run.status, "AWAITING_APPROVAL")
            self.assertIsNone(db.get(AiTask, dtask).lease_expires_at)
            review = db.scalars(select(RehearsalReview)).one()
            self.assertIn("AI 未分析视频", review.content["boundary_note"])
            self.assertEqual(db.scalars(select(RehearsalIssueLedger)).one().occurrence_count, 1)
            proposals = db.scalars(select(AgentPatchProposal)).all()
            self.assertEqual({p.target_type for p in proposals}, set(TARGETS))
            self.assertTrue(all(p.status == "PENDING" for p in proposals))
            self.assertIsNone(db.get(MusicalScript, script.id).edited_content)
            plan = db.scalar(
                select(AgentStepLedger).where(AgentStepLedger.run_id == drun, AgentStepLedger.step_key == DIAG[0])
            )
            t = ToolRegistry(
                db, drun, project, self.client.settings, run.entity_registry, plan.output_snapshot["hits"]
            )
            p = proposals[0]
            args = {
                "run_id": str(drun),
                "project_id": str(project),
                "target_id": str(p.target_id),
                "target_type": p.target_type,
                "json_path": p.json_path,
                "operation": p.operation,
                "rationale": p.rationale,
                "citations": p.citations,
                "after_value": p.after_value,
                "idempotency_key": p.idempotency_key,
            }
            self.assertEqual(t.call("propose_artifact_patch", args)["proposal_id"], str(p.id))
            replay = t.call("propose_artifact_patch", {**args, "after_value": "重复投递不覆盖原建议"})
            self.assertEqual(replay["after_value"], p.after_value)
            self.assertEqual(len(db.scalars(select(AgentPatchProposal)).all()), 4)
            with self.assertRaises(ValueError):
                t.call("execute_sql", {})
            with self.assertRaises(ValidationError):
                t.call("search_hakka_corpus", {"query": "童谣", "top_k": "4"})
            with self.assertRaises(ValueError):
                t.call("propose_artifact_patch", {**args, "idempotency_key": "new", "citations": ["HK-999"]})

    def test_failure_releases_lease_and_resume_replays_completed_steps(self):
        task, rid = self.create()
        original = self.runner.model.respond
        calls = []

        def fail_once(action, *args):
            calls.append(action)
            if action == "musical_fusion_plan":
                raise RuntimeError("模拟供应商超时")
            return original(action, *args)

        with (
            patch.object(self.runner.model, "respond", side_effect=fail_once),
            self.assertRaisesRegex(RuntimeError, "超时"),
        ):
            self.runner.run(task, rid)
        with self.sessions.begin() as db:
            run, job = db.get(AgentRun, rid), db.get(AiTask, task)
            self.assertEqual(
                (run.status, job.status, job.lease_epoch, job.lease_expires_at), ("FAILED", "FAILED", 1, None)
            )
            # 对应 API /resume 已提交、即将被 Worker 消费时的状态。
            run.status, job.status = "PLANNING", "PENDING"
        with patch.object(self.runner.model, "respond", wraps=original) as second:
            self.runner.run(task, rid)
            self.assertEqual(
                [c.args[0] for c in second.call_args_list], ["musical_fusion_plan", "role_training_plan"]
            )
        self.runner.run(task, rid)  # Redis 重复投递终态任务。
        with self.sessions() as db:
            self.assertEqual(db.get(AiTask, task).lease_epoch, 2)
            self.assertEqual(db.get(AgentRun, rid).status, "SUCCEEDED")
            self.assertEqual(len(db.scalars(select(MusicalProject)).all()), 1)
            self.assertEqual(len(db.scalars(select(SongAdaptation)).all()), 1)

    def test_video_boundary_negative_safety_and_patch_schema(self):
        guards = GuardrailEngine()
        doc, _ = self.client.generate_rehearsal_review(REVIEW)
        doc["overview"] = "从视频画面看到，视频第3秒动作不标准"
        doc["boundary_note"] = "教师复核"
        reg = {"characters": [], "actor_count": 8, "stage_space": "小教室", "age_group": "6-8岁"}
        self.assertEqual(
            {v.code for v in guards.verify("rehearsal_review", doc, reg).violations},
            {"VIDEO_NOTICE", "VIDEO_CLAIM"},
        )
        fusion, _ = self.client.generate_musical_fusion(GOAL)
        reg["characters"] = [{"name": r} for s in fusion["segments"] for r in s["singing_roles"]]
        fusion["segments"][0]["safety_note"] = "禁止托举、连续翻滚"
        self.assertTrue(guards.verify("musical_fusion_plan", fusion, reg).passed)
        fusion["segments"][0]["formation_suggestion"] = "3排，每排5人"
        self.assertIn(
            "FORMATION_SIZE", [v.code for v in guards.verify("musical_fusion_plan", fusion, reg).violations]
        )
        fusion["segments"][0]["stage_direction"] = "禁止托举，但随后安排空中托举"
        self.assertIn(
            "UNSAFE_ACTION", [v.code for v in guards.verify("musical_fusion_plan", fusion, reg).violations]
        )
        fusion["actor_count"] = 9
        self.assertIn("CAPACITY", [v.code for v in guards.verify("musical_fusion_plan", fusion, reg).violations])
        for p in [
            {"json_path": "segments[99]", "operation": "replace", "after_value": {}},
            {"json_path": "segments", "operation": "replace", "after_value": []},
        ]:
            self.assertEqual(
                guards.patch("musical_fusion_plan", fusion, p, reg, []).violations[0].guard_name,
                "PatchPathValidGuard",
            )

    def test_safety_negation_stops_at_clause_or_change_of_action(self):
        """真模型的禁用清单、替代建议可保留；转折、保护条件或下一项实做仍须拦截。"""
        fusion, _ = self.client.generate_musical_fusion(GOAL)
        registry = {**GOAL, "characters": []}
        safe = [
            "禁止空中托举、硬地跪跳、连续翻滚及强迫下腰", "无站立、跳跃、托举",
            "以屈膝停顿替代下腰", "彻底排除翻滚、托举", "已驳回‘连续后手翻’建议",
            "禁用课前讨论时曾经提出的那些需要离开地面或者快速翻转的空中托举",
            "杜绝硬地跪跳", "删去强迫下腰", "免去连续翻滚", "取消托举", "以举臂替换托举", "全程无任何形式的托举",
            "原建议‘空中托举表现月亮升起’已驳回", "剧本摒弃高危托举动作", "已彻底否决‘空中托举’建议",
            "高潮改为前后排依次举臂，非托举", "规避硬地跪跳风险[SF-009]", "防止空中托举碰撞",
            "防范强迫下腰风险", "远离连续翻滚", "严防闭灯奔跑交叉", "防止安排空中托举",
        ]
        unsafe = [
            "安排空中托举", "安排硬地跪跳", "禁止托举，随后连续后手翻", "禁止托举但安排硬地跪跳",
            "为防止碰撞而安排空中托举", "为规避跌倒风险安排硬地跪跳", "已规避跳跃风险，仍要求硬地跪跳",
            "禁止托举转而连续翻滚", "禁止托举改为强迫下腰", "禁止托举；连续后手翻",
            "无保护托举", "无任何保护的托举", "替代方案是托举", "将踏步替换为空中托举", "原建议‘托举’已驳回，随后安排硬地跪跳",
            "禁止" + "甲" * 41 + "托举", "非常适合安排空中托举",
        ]
        for should_block, phrases in ((False, safe), (True, unsafe)):
            for phrase in phrases:
                with self.subTest(phrase=phrase):
                    fusion["segments"][0]["safety_note"] = phrase
                    report = GuardrailEngine().verify("musical_fusion_plan", fusion, registry)
                    self.assertEqual(any(v.code == "UNSAFE_ACTION" for v in report.violations), should_block)

    def test_video_notice_word_order_does_not_exempt_visual_claims(self):
        doc, _ = self.client.generate_rehearsal_review(REVIEW)
        for wording in ("AI未分析任何视频内容", "AI未对视频进行分析", "AI没有分析视频画面"):
            with self.subTest(wording=wording):
                doc["boundary_note"] = "视频仅供人工查看，" + wording
                doc["overview"] = "教师记录了换位节奏。"
                self.assertTrue(GuardrailEngine().verify("rehearsal_review", doc, GOAL).passed)
                doc["overview"] = "排除节奏问题，但视频画面显示孩子抢拍。"
                report = GuardrailEngine().verify("rehearsal_review", doc, GOAL)
                self.assertEqual([v.code for v in report.violations], ["VIDEO_CLAIM"])

    def test_repeated_local_paths_do_not_overwrite_unreported_fields(self):
        original = {"director_notes": ["原稿"], "title": "保留"}
        field = {"json_path": "director_notes"}
        edit = {"json_path": "director_notes", "value": ["安全说明", "依据 [SF-010]"]}
        fixed = self.runner._local_edits(original, [field, field], {"edits": [edit, edit, edit]})
        self.assertEqual(fixed, {"director_notes": edit["value"], "title": "保留"})
        self.assertEqual(original["director_notes"], ["原稿"])
        with self.assertRaisesRegex(ValueError, "越过"):
            self.runner._local_edits(original, [field], {"edits": [edit, {"json_path": "title", "value": ""}]})

    def test_two_round_bound_and_fenced_outputs(self):
        task, rid = self.create()
        original = self.runner.model.respond

        def stubborn(action, compiled, tier, inputs):
            doc, usage = original(action, compiled, tier, inputs)
            if action == "musical_script":
                doc["acts"][0]["dialogues"][0]["role_name"] = "未知演员"
            if action == "revise":
                for edit in doc["edits"]:
                    edit["value"] = "仍然未知"
            return doc, usage

        with (
            patch.object(self.runner.model, "respond", side_effect=stubborn),
            self.assertRaisesRegex(ValueError, "两轮"),
        ):
            self.runner.run(task, rid)
        with self.sessions() as db:
            run = db.get(AgentRun, rid)
            self.assertEqual((run.status, run.guardrail_summary["repair_rounds"]), ("FAILED", 2))
            self.assertIsNone(db.get(AiTask, task).lease_expires_at)
            self.assertEqual(db.scalars(select(MusicalScript)).all(), [])
            last = db.scalar(select(AgentStepLedger).where(AgentStepLedger.step_key == "generate_script.repair.2"))
            self.assertEqual((last.status, last.guardrail_report["violations_after"]), ("FAILED", 1))

    def test_wrapped_plan_keeps_strict_validation(self):
        """解包一层后仍校验 focus 和幕序；显式顶层错误不能通过包装字段绕过。"""
        original = self.runner.model.respond
        for answer, valid in (
            ({"plan": {"focus": "对齐拍点", "act_index": "0"}}, True),
            ({"plan": {"focus": "  "}, "final_plan": {"focus": "对齐拍点"}}, True),
            ({"plan": {"focus": "对齐拍点", "act_index": -1}}, False),
            ({"focus": None, "plan": {"focus": "对齐拍点"}}, False),
            ({"final_plan": {"focus": ["对齐拍点"]}}, False),
        ):
            with self.subTest(answer=answer):
                task, rid = self.create()

                def respond(action, compiled, tier, inputs):
                    if action == "plan":
                        return answer, {}
                    return original(action, compiled, tier, inputs)

                with patch.object(self.runner.model, "respond", side_effect=respond):
                    if valid:
                        self.runner.run(task, rid)
                        with self.sessions() as db:
                            dag = db.get(AgentRun, rid).plan_dag
                            self.assertEqual((dag["focus"], dag["act_index"]), ("对齐拍点", 0))
                    else:
                        with self.assertRaisesRegex(ValueError, "幕序或排练重点"):
                            self.runner.run(task, rid)

    def test_lite_schema_collapse_regenerates_from_original_context_on_pro(self):
        task, rid = self.create()
        original = self.runner.model.respond
        requests = []

        def respond(action, compiled, tier, inputs):
            if action == "song_adaptation":
                requests.append((tier, deepcopy(compiled)))
                if tier == "lite":
                    return {"plan": "误包的规划草案"}, {"prompt_tokens": 17}
                doc, _ = original(action, compiled, tier, inputs)
                return doc, {"prompt_tokens": 93, "cached_tokens": 41}
            return original(action, compiled, tier, inputs)

        # 完整重生成无需解析或修改错误根对象的路径。
        with (
            patch.object(self.runner.model, "respond", side_effect=respond),
            patch.object(self.runner, "_local_edits", side_effect=AssertionError("结构错误应重新生成")),
        ):
            self.runner.run(task, rid)
        self.assertEqual([tier for tier, _ in requests], ["lite", "pro"])
        first, repair = (request for _, request in requests)
        self.assertEqual(repair["messages"][:-1], first["messages"])
        scene = json.loads(repair["messages"][-1]["content"])["scene_slice"]
        self.assertEqual(scene["action"], "song_adaptation")
        self.assertIn("sections", {e["json_path"] for e in scene["schema_errors"]})
        self.assertNotIn("误包的规划草案", repair["messages"][-1]["content"])
        nbytes = len(json.dumps(repair["messages"], ensure_ascii=False, separators=(",", ":")).encode())
        self.assertEqual(repair["context_metrics"]["compiled_bytes"], nbytes)
        self.assertEqual(
            repair["context_metrics"]["rag_chunk_codes"], first["context_metrics"]["rag_chunk_codes"]
        )
        with self.sessions() as db:
            steps = {
                s.step_key: s
                for s in db.scalars(select(AgentStepLedger).where(AgentStepLedger.run_id == rid))
            }
            fix = steps[BOOT[2] + ".repair.1"]
            self.assertEqual(steps[BOOT[2]].model_tier, "lite")
            self.assertEqual(
                (fix.step_type, fix.model_tier, fix.model),
                ("CRITIQUE_REPAIR", "pro", self.client.model_router.resolve("pro")[1]),
            )
            self.assertEqual((fix.prompt_tokens, fix.cached_tokens), (93, 41))
            self.assertEqual(fix.guardrail_report["repair_strategy"], "schema_regeneration")
            self.assertTrue(fix.guardrail_report["passed"])
            self.assertEqual(db.scalars(select(SongAdaptation)).one().raw_model_info["model"], fix.model)
            self.assertEqual(steps[BOOT[4]].model_tier, "lite")
            self.assertNotIn(BOOT[4] + ".repair.1", steps)

    def test_lite_business_violation_uses_pro_local_edits_only(self):
        task, rid = self.create()
        original = self.runner.model.respond
        song_drafts, repairs = [], []

        def respond(action, compiled, tier, inputs):
            doc, usage = original(action, compiled, tier, inputs)
            if action == "song_adaptation":
                self.assertEqual(tier, "lite")
                doc["sections"][0]["suggested_roles"][0] = "虚构领唱"
                song_drafts.append(deepcopy(doc))
            elif action == "revise":
                fields = json.loads(compiled["messages"][-1]["content"])["scene_slice"]["fields"]
                repairs.append((tier, [f["json_path"] for f in fields]))
            return doc, usage

        with patch.object(self.runner.model, "respond", side_effect=respond):
            self.runner.run(task, rid)
        self.assertEqual(repairs, [("pro", ["sections[0].suggested_roles[0]"])])
        self.assertEqual(len(song_drafts), 1)
        expected = song_drafts[0]
        expected["sections"][0]["suggested_roles"][0] = "全体"
        with self.sessions() as db:
            self.assertEqual(db.scalars(select(SongAdaptation)).one().content, expected)
            fix = db.scalar(
                select(AgentStepLedger).where(
                    AgentStepLedger.run_id == rid, AgentStepLedger.step_key == BOOT[2] + ".repair.1"
                )
            )
            self.assertEqual((fix.model_tier, fix.guardrail_report["repair_strategy"]), ("pro", "local_edits"))

    def test_bounded_planning_probes_and_patch_self_repair(self):
        task, rid = self.create()
        original = self.runner.model.respond

        def probe(action, compiled, tier, inputs):
            if action == "plan":
                return {
                    "probes": [{"name": "search_hakka_corpus", "arguments": {"query": f"杯花舞{i}", "top_k": 1}}
                               for i in range(6)]
                }, {"prompt_tokens": 9, "cached_tokens": 2, "completion_tokens": 1}
            if action == "final_plan":
                return {"final_plan": {"focus": "走位", "act_index": "0"}}, {"prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0}
            return original(action, compiled, tier, inputs)

        with patch.object(self.runner.model, "respond", side_effect=probe):
            self.runner.run(task, rid)
        with self.sessions() as db:
            run = db.get(AgentRun, rid)
            self.assertEqual(run.usage_summary["prompt_tokens"], 9)
            self.assertEqual(run.plan_dag["act_index"], 0)
            plan = db.scalar(select(AgentStepLedger).where(AgentStepLedger.run_id == rid, AgentStepLedger.step_key == BOOT[0]))
            queries = [call["arguments"].get("query") for call in plan.tool_interactions[-4:]]
            self.assertEqual(queries, [f"杯花舞{i}" for i in range(4)])
            project = run.project_id
        task, rid = self.create(project)

        def invalid_patch(action, compiled, tier, inputs):
            result, usage = original(action, compiled, tier, inputs)
            if action == "patches":
                result["calls"][0]["json_path"] = "acts[99].missing"
            return result, usage

        with patch.object(self.runner.model, "respond", side_effect=invalid_patch):
            self.runner.run(task, rid)
        with self.sessions() as db:
            run = db.get(AgentRun, rid)
            self.assertEqual((run.status, run.guardrail_summary["repair_rounds"]), ("AWAITING_APPROVAL", 1))
            self.assertEqual(len(db.scalars(select(AgentPatchProposal)).all()), 4)

    def test_deepseek_and_qwen_native_sdk_without_network(self):
        for provider, name in [("deepseek", "deepseek-v4-pro"), ("qwen", "qwen3.7-max")]:
            with self.subTest(provider=provider):
                settings = WorkerSettings(
                    llm_mock_mode=False,
                    deepseek_api_key="test",
                    qwen_api_key="test",
                    harness_pro_provider=provider,
                    harness_pro_model=name,
                )
                client = LLMClient(settings)

                def respond(req):
                    sent = json.loads(req.content)
                    self.assertEqual(sent["model"], name)
                    self.assertEqual([t["function"]["name"] for t in sent["tools"]], ["propose_artifact_patch"])
                    args = {"json_path": "director_notes"}
                    call = {
                        "id": "call1",
                        "type": "function",
                        "function": {"name": "propose_artifact_patch", "arguments": json.dumps(args)},
                    }
                    return httpx.Response(
                        200,
                        json={
                            "id": "mock",
                            "object": "chat.completion",
                            "model": name,
                            "created": 1,
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "tool_calls": [call]},
                                    "finish_reason": "tool_calls",
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 10,
                                "completion_tokens": 3,
                                "total_tokens": 13,
                                "prompt_tokens_details": {"cached_tokens": 4},
                            },
                        },
                    )

                sdk = OpenAI(
                    api_key="test",
                    base_url="https://offline.invalid/v1",
                    http_client=httpx.Client(transport=httpx.MockTransport(respond)),
                )
                self.addCleanup(sdk.close)
                client.clients[provider] = sdk
                result, usage = DirectorModel(client).respond(
                    "patches", {"messages": [{"role": "user", "content": "测试"}]}, "pro", {}
                )
                self.assertEqual(result["calls"][0]["json_path"], "director_notes")
                self.assertEqual(usage["cached_tokens"], 4)

    def test_native_probe_budget_precedes_argument_decoding(self):
        """第五个未执行的探针即使参数残缺，也不能影响已经获准的前四个只读调用。"""
        client = LLMClient(WorkerSettings(llm_mock_mode=False))
        name = "search_hakka_corpus"
        calls = [SimpleNamespace(function=SimpleNamespace(name=name, arguments=json.dumps({"query": str(i)})))
                 for i in range(4)]
        calls.append(SimpleNamespace(function=SimpleNamespace(name="extra", arguments="{")))
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=calls),
                                                           finish_reason="tool_calls")], usage=None)
        with patch.object(client, "_chat_completion", return_value=response):
            result, _ = DirectorModel(client).respond("plan", {"messages": []}, "lite", {"read_tools": {name}})
        self.assertEqual([p["arguments"]["query"] for p in result["probes"]], ["0", "1", "2", "3"])

    def test_fenced_empty_native_proposal_list(self):
        """供应商未调用工具时，兼容用 Markdown 包裹的显式空清单。"""
        client = LLMClient(WorkerSettings(llm_mock_mode=False))
        message = SimpleNamespace(content='```json\n{"calls": []}\n```', tool_calls=[])
        response = SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=None)
        with patch.object(client, "_chat_completion", return_value=response):
            result, _ = DirectorModel(client).respond("patches", {"messages": []}, "pro", {})
        self.assertEqual(result, {"calls": []})

    def test_native_model_sends_compiled_messages_and_only_staging_tool(self):
        client = LLMClient(WorkerSettings(llm_mock_mode=False))
        model = DirectorModel(client)
        args = {"json_path": "director_notes"}
        call = SimpleNamespace(function=SimpleNamespace(name="propose_artifact_patch", arguments=json.dumps(args)))
        response = SimpleNamespace(
            usage={"prompt_tokens": 20, "completion_tokens": 3, "prompt_cache_hit_tokens": 10},
            choices=[SimpleNamespace(finish_reason="tool_calls", message=SimpleNamespace(tool_calls=[call]))],
        )
        messages = [
            {"role": "system", "content": "固定前缀"},
            {"role": "user", "content": "锚点"},
            {"role": "user", "content": "切片"},
        ]
        with patch.object(client, "_chat_completion", return_value=response) as transport:
            result, usage = model.respond("patches", {"messages": messages}, "pro", {})
        self.assertEqual(result, {"calls": [args]})
        self.assertIs(transport.call_args.args[2], messages)
        self.assertEqual(
            [t["function"]["name"] for t in transport.call_args.kwargs["tools"]], ["propose_artifact_patch"]
        )
        self.assertEqual(usage["cached_tokens"], 10)
