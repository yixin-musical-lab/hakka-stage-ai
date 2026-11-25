"""在临时目录验收发布命令、各指标的分母和云端协议。全部测试禁止付费调用。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.config import WorkerSettings
from app.director_agent import DirectorAgentRunner
from app.director_model import DirectorModel
from app.llm_client import LLMClient

from evals.fixtures import STEP, bootstrap_goal, create_run, ledger
from evals.report import summarize_live
from evals.run_benchmark import DATASET, create_lab, live, sample


class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = json.loads(DATASET.read_text(encoding="utf-8"))

    def test_golden_coverage(self):
        groups = (
            "bootstrap_standard",
            "adversarial_duration",
            "adversarial_character",
            "adversarial_safety",
            "rag_and_citation",
            "rehearsal_context_and_resume",
        )
        self.assertEqual(Counter(c["category"] for c in self.cases), dict(zip(groups, (10, 8, 8, 8, 8, 8))))
        self.assertEqual(len({c["id"] for c in self.cases}), 50)
        self.assertEqual(len({c["task"] for c in self.cases}), 50)
        self.assertEqual(len({c["category"] for c in sample(self.cases, 10)}), 6)
        for c in self.cases:
            with self.subTest(case=c["id"]):
                self.assertIn(c["target"], STEP)
                self.assertIn(c["goal"]["age_group"], ("6-8岁", "8-10岁", "10-12岁"))
                self.assertTrue(c["task"] and c["goal"]["theme"] and c["goal"]["duration_minutes"] > 0)
                if c["category"] == "rag_and_citation":
                    self.assertTrue(c["expected_codes"] and c["query"] and c["citation"]["chunk_code"])

    def test_offline_cli_no_network_and_reports(self):
        # 子进程入口与正式命令共用 argparse、数据库及报告生成器，审计钩子使意外联网直接失败。
        script = """import sys, runpy
def no_network(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        raise AssertionError('offline attempted network')
sys.addaudithook(no_network)
runpy.run_module('evals.run_benchmark', run_name='__main__')"""
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.run(
                [sys.executable, "-c", script, "--report-dir", temp],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=120,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads((Path(temp) / "benchmark_offline.json").read_text(encoding="utf-8"))
            self.assertIn("逐例结果", (Path(temp) / "benchmark_offline.md").read_text(encoding="utf-8"))
            self.assertIn("50 条样本", result.stdout)
        self.assertEqual(report["corpus"], {"documents": 31, "chunks": 64})
        self.assertEqual([r["id"] for r in report["cases"]], [c["id"] for c in self.cases])
        self.assertFalse(any(r.get("run_error") for r in report["cases"]))
        metrics = report["metrics"]
        for arm in metrics["retrieval"].values():
            self.assertEqual(arm["queries"], 8)
            self.assertTrue(0 < arm["recall_at_3"] <= 1 and 0 < arm["mrr_at_15"] <= 1)
        for evidence in metrics["citations"].values():
            self.assertEqual((evidence["denominator"], evidence["rate"]), (2, 1))
        repeated = next(r for r in report["cases"] if r["id"] == "D8")["guard"]
        self.assertEqual([r["passed"] for r in repeated["reports"]], [False, False, True])
        guards = metrics["guard"]
        self.assertEqual(guards["baseline_pass"]["denominator"], 37)
        self.assertLess(guards["baseline_pass"]["rate"], guards["agent_final_pass"]["rate"])
        for key in (
            "gold_agreement",
            "risk_block",
            "capacity_block",
            "negative_allowed",
            "video_final_pass",
            "invalid_patch_block",
            "patch_final_pass",
        ):
            self.assertEqual(guards[key]["rate"], 1, key)
        self.assertEqual(metrics["context"]["stable_prefix"]["rate"], 1)
        self.assertLess(metrics["context"]["compiled_bytes"], metrics["context"]["raw_bytes"])
        self.assertEqual(metrics["resume"]["skipped"]["rate"], 1)
        self.assertTrue(0 < metrics["resume"]["saved_calls"]["rate"] < 1)

    def test_live_requires_explicit_budget_and_key(self):
        for options in ([], ["--limit", "0"], ["--limit", "1"]):
            with self.subTest(options=options):
                env = {**os.environ, "DEEPSEEK_API_KEY": "", "QWEN_API_KEY": "", "PYTHONIOENCODING": "utf-8"}
                result = subprocess.run(
                    [sys.executable, "-m", "evals.run_benchmark", "--mode", "live", *options],
                    cwd=ROOT,
                    env=env,
                    check=False,
                    capture_output=True,
                    encoding="utf-8",
                    timeout=30,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn("error:", result.stderr)

    def test_live_long_input_matches_frozen_contract(self):
        """两臂共享的长剧本应与演员表、时长及请求的目标幕次一致。"""
        engine, sessions, _ = create_lab()
        self.addCleanup(engine.dispose)
        client = LLMClient(WorkerSettings(llm_mock_mode=True))
        for case in (c for c in self.cases if "context" in c):
            with self.subTest(case=case["id"]):
                ids = live.prepare(case, sessions, client)
                payload = live.baseline_input(sessions, ids, client)
                script = payload["artifacts"]["musical_script"]
                registry = payload["entity_registry"]
                self.assertEqual(
                    sum(a["duration_minutes"] for a in script["acts"]), registry["duration_minutes"]
                )
                names = {c["name"] for c in registry["characters"]}
                self.assertTrue(
                    all(line["role_name"] in names for a in script["acts"] for line in a["dialogues"])
                )
                self.assertEqual(
                    payload["goal"]["related_scene"], script["acts"][case["context"]["act_index"]]["name"]
                )

    def test_failed_live_agent_keeps_ledger_and_scrubs_diagnostics(self):
        engine, sessions, _ = create_lab()
        self.addCleanup(engine.dispose)
        case = self.cases[0]
        secret = "synthetic-credential-for-redaction"
        client = LLMClient(WorkerSettings(llm_mock_mode=True, qwen_api_key=secret))
        original = DirectorModel.respond

        def stubborn(model, action, compiled, tier, inputs):
            doc, usage = original(model, action, compiled, tier, inputs)
            if action == "musical_script":
                doc["acts"][0]["dialogues"][0]["role_name"] = secret
            if action == "revise":
                for edit in doc["edits"]:
                    edit["value"] = secret
            return doc, usage

        with patch.object(DirectorModel, "respond", stubborn):
            ids = create_run(sessions, bootstrap_goal(case))
            result = live.run_agent(sessions, ids, client, case)
        self.assertFalse(result["final_pass"])
        self.assertEqual(result["error_type"], "ValueError")
        self.assertIn("两轮修复后仍有违规", result["error_detail"])
        self.assertEqual(result["failed_steps"], ["generate_script.repair.2"])
        for step in ("generate_script.verify", "generate_script.repair.1", "generate_script.repair.2"):
            self.assertFalse(result["reports"][step]["passed"])
            self.assertEqual(result["reports"][step]["violations"][0]["actual"], "[已脱敏]")
        self.assertNotIn(secret, json.dumps(result))

        # 解析失败时甚至没有首个 guardrail_report，也要给出具体失败步骤和安全的运行错误。
        ids = create_run(sessions, bootstrap_goal(case))
        with patch.object(DirectorModel, "respond", side_effect=ValueError("规划失败 " + secret)):
            result = live.run_agent(sessions, ids, client, case)
        self.assertEqual(result["failed_steps"], ["plan_and_retrieve"])
        self.assertIn("plan_and_retrieve", result["reports"])
        self.assertEqual(result["error_detail"], "规划失败 [已脱敏]")

    def test_live_arms_use_real_protocol_with_recorded_responses(self):
        # 录制既有离线模型的业务候选，仅替换云端传输。两臂各自组装消息、走正式解析/计量及评分。
        engine, sessions, _ = create_lab()
        self.addCleanup(engine.dispose)
        case = self.cases[0]
        offline = LLMClient(WorkerSettings(llm_mock_mode=True))
        ids = create_run(sessions, bootstrap_goal(case))
        DirectorAgentRunner(offline, sessions).run(*ids)
        snapshots = {r.step_key: r.output_snapshot for r in ledger(sessions, ids[1])}
        bundle = {k: snapshots[v]["candidate"] for k, v in STEP.items() if v in snapshots}

        def wire(client, provider, model, messages, *args, **kwargs):
            if len(messages) == 2:
                doc = bundle
            else:
                action = json.loads(messages[-1]["content"])["scene_slice"]["action"]
                doc = {"focus": case["task"], "act_index": 0} if action == "plan" else bundle[action]
            msg = SimpleNamespace(content=json.dumps(doc), tool_calls=[])
            return SimpleNamespace(
                choices=[SimpleNamespace(message=msg, finish_reason="stop")],
                usage={
                    "prompt_tokens": 100,
                    "completion_tokens": 15,
                    "prompt_tokens_details": {"cached_tokens": 30},
                },
            )

        with patch.object(LLMClient, "_chat_completion", wire):
            rows = live.evaluate(
                [case], sessions, WorkerSettings(llm_mock_mode=False, deepseek_api_key="test")
            )
        for arm, count in (("baseline", 1), ("agent", 5)):
            metrics = summarize_live(rows)[arm]
            self.assertTrue(rows[0][arm]["first_pass"] and rows[0][arm]["final_pass"], rows[0][arm])
            self.assertEqual(metrics["prompt_tokens"], count * 100)
            self.assertAlmostEqual(metrics["cache_hit"]["rate"], 0.3)
            self.assertGreater(metrics["p95_latency_ms"], 0)
