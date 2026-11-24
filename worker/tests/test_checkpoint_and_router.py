import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from openai.types.completion_usage import CompletionUsage
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.orm import sessionmaker

from app.checkpoint_runner import CheckpointRunner, LeaseUnavailableError, StaleLeaseError, StepResult
from app.config import WorkerSettings, get_settings
from app.database import Base
from app.llm_client import LLMClient
from app.main import _dispatch_task
from app.model_router import ModelRouter, extract_usage
from app.models import AgentRun, AgentStepLedger, AiTask
from app.trace import bind_trace_id, get_trace_id


LESSON_INPUT = {"duration_minutes": 40, "theme": "山歌", "dance_style": "律动", "age_group": "8岁"}


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite+pysqlite:///:memory:")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.assertIn("uq_agent_step_ledgers_run_step", {
            item["name"] for item in inspect(engine).get_unique_constraints("agent_step_ledgers")
        })
        self.sessions = sessionmaker(engine)
        with self.sessions.begin() as db:
            task = AiTask(task_type="project_bootstrap", business_id=uuid4(), input_snapshot={})
            db.add(task)
            db.flush()
            run = AgentRun(task_id=task.id, mode="project_bootstrap", trace_id="test", created_by="teacher")
            db.add(run)
            db.flush()
            self.task_id, self.run_id = task.id, run.id

    def claim(self):
        return CheckpointRunner.claim(self.task_id, sessions=self.sessions, lease_seconds=90)

    def step(self, runner, execute):
        return runner.run_step(self.run_id, "draft", execute, step_index=1, step_type="LLM_GENERATE",
                               model_tier="lite", provider="deepseek", model="deepseek-v4-flash")

    def test_claim_release_and_replay_completed_snapshot(self):
        runner = self.claim()
        self.assertEqual(runner.lease_epoch, 1)
        with self.assertRaises(LeaseUnavailableError):
            self.claim()
        execute = Mock(return_value=StepResult({"title": "初稿"}, usage={
            "prompt_tokens": 40, "completion_tokens": 8, "prompt_cache_hit_tokens": 12,
        }))
        first = self.step(runner, execute)
        runner.release()
        with self.assertRaises(StaleLeaseError):
            self.step(runner, execute)
        next_runner = self.claim()
        self.assertEqual(next_runner.lease_epoch, 2)
        self.assertEqual(self.step(next_runner, execute), first)
        execute.assert_called_once()
        with self.sessions() as db:
            ledger = db.scalars(select(AgentStepLedger)).one()
            self.assertEqual((ledger.status, ledger.prompt_tokens, ledger.completion_tokens, ledger.cached_tokens),
                             ("COMPLETED", 40, 8, 12))
            task = db.get(AiTask, self.task_id)
            self.assertEqual(task.checkpoint_step, "draft")
            self.assertGreater(task.lease_expires_at, datetime.utcnow())

    def test_takeover_during_call_fences_old_success_and_failure(self):
        # 在旧 Worker 的回调内部用独立事务制造超时并接管，正好覆盖“先查再写”的竞争窗口。
        for fails in (False, True):
            with self.subTest(old_call_fails=fails):
                old = self.claim()
                key = f"race-{fails}"

                successor = None

                def slow_call():
                    nonlocal successor
                    with self.sessions.begin() as db:
                        db.get(AiTask, self.task_id).lease_expires_at = datetime.utcnow() - timedelta(seconds=1)
                    successor = self.claim()
                    self.assertEqual(successor.lease_epoch, old.lease_epoch + 1)
                    successor.run_step(self.run_id, key, lambda: {"owner": "new"}, step_index=1, step_type="TOOL_READ")
                    if fails:
                        raise RuntimeError("旧模型调用失败")
                    return {"owner": "old"}

                with self.assertRaises(StaleLeaseError):
                    old.run_step(self.run_id, key, slow_call, step_index=1, step_type="TOOL_READ")
                with self.sessions() as db:
                    stored = db.scalars(select(AgentStepLedger).where(AgentStepLedger.step_key == key)).one()
                    self.assertEqual((stored.status, stored.output_snapshot), ("COMPLETED", {"owner": "new"}))
                successor.release()

    def test_failed_step_retries_same_row_and_cannot_write_to_other_task(self):
        runner = self.claim()
        with self.assertRaisesRegex(RuntimeError, "失败"):
            self.step(runner, Mock(side_effect=RuntimeError("失败")))
        with self.sessions.begin() as db:
            self.assertEqual(db.scalar(select(AgentStepLedger.status)), "FAILED")
            other = AiTask(task_type="project_bootstrap", business_id=uuid4(), input_snapshot={})
            db.add(other)
            db.flush()
            run = AgentRun(task_id=other.id, trace_id="other", mode="project_bootstrap", created_by="teacher")
            db.add(run)
            db.flush()
            other_id = run.id
        action = Mock()
        with self.assertRaises(ValueError):
            runner.run_step(other_id, "other", action, step_type="PLAN", step_index=0)
        action.assert_not_called()
        self.assertEqual(self.step(runner, lambda: {"retry": True}), {"retry": True})
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(AgentStepLedger)), 1)


class RoutingAndTraceTests(unittest.TestCase):
    def test_consumer_binds_logs_and_restores_trace_even_on_failure(self):
        traces = []

        def capture(*_args):
            traces.append(get_trace_id())
            raise ValueError("消费异常")

        output = io.StringIO()
        with bind_trace_id("previous"), redirect_stdout(output), patch("app.main._process_task", side_effect=capture):
            for payload in ({"trace_id": "sent-by-api"}, {}):
                with self.assertRaises(ValueError):
                    _dispatch_task(payload, Mock())
                self.assertEqual(get_trace_id(), "previous")
        self.assertEqual(traces[0], "sent-by-api")
        self.assertRegex(traces[1], "^[a-f0-9]{32}$")
        self.assertIn("trace_id=sent-by-api", output.getvalue())

    def test_routes_use_environment_and_existing_provider_whitelist(self):
        with patch.dict("os.environ", {
            "HARNESS_LITE_PROVIDER": "qwen", "HARNESS_LITE_MODEL": "qwen3.6-flash",
            "HARNESS_PRO_PROVIDER": "deepseek", "HARNESS_PRO_MODEL": "deepseek-v4-pro",
        }):
            settings = get_settings()
        router = ModelRouter(settings)
        self.assertEqual(router.resolve("pro"), ("deepseek", "deepseek-v4-pro"))
        self.assertEqual(router.resolve("lite"), ("qwen", "qwen3.6-flash"))
        with self.assertRaises(ValueError):
            router.resolve("unknown")
        with self.assertRaises(ValueError):
            ModelRouter(WorkerSettings(harness_lite_model="qwen3.6-flash")).resolve("lite")

        client = LLMClient(settings.model_copy(update={"llm_mock_mode": True}))
        _, info = client.generate_lesson_plan({**LESSON_INPUT, "model_tier": "lite"})
        self.assertEqual((info["provider"], info["model"]), ("qwen", "qwen3.6-flash"))
        _, legacy = client.generate_lesson_plan({**LESSON_INPUT, "llm_provider": "qwen", "llm_model": "qwen3.7-max"})
        self.assertEqual(legacy["model"], "qwen3.7-max")

    def test_both_cache_formats_and_missing_usage(self):
        totals = {"prompt_tokens": 18, "completion_tokens": 9, "cached_tokens": 7}
        sdk = CompletionUsage(prompt_tokens=18, completion_tokens=9, total_tokens=27,
                              prompt_tokens_details={"cached_tokens": 7})
        self.assertEqual(extract_usage(sdk), totals)
        deepseek = dict(sdk.model_dump(), prompt_cache_hit_tokens=0)
        self.assertEqual(extract_usage(deepseek), {**totals, "cached_tokens": 0})
        self.assertEqual(extract_usage(totals), totals)
        self.assertEqual(extract_usage(None), dict.fromkeys(totals, 0))

    def test_real_client_path_counts_generation_and_json_repair(self):
        settings = WorkerSettings()
        draft, _ = LLMClient(WorkerSettings(llm_mock_mode=True)).generate_lesson_plan(LESSON_INPUT)
        usage = CompletionUsage(prompt_tokens=20, completion_tokens=3, total_tokens=23, prompt_cache_hit_tokens=5)

        def response(content):
            return SimpleNamespace(usage=usage, choices=[
                SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")
            ])

        client = LLMClient(settings)
        with patch.object(client, "_chat_completion", side_effect=[response("{"), response(json.dumps(draft))]):
            _, info = client.generate_lesson_plan({"model_tier": "pro"})
        self.assertEqual(info["token_usage"], {"prompt_tokens": 40, "completion_tokens": 6, "cached_tokens": 10})
        self.assertEqual(info["usage"]["prompt_tokens"], 20)


if __name__ == "__main__":
    unittest.main()
