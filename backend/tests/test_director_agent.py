import copy
import json
import os
from pathlib import Path
import subprocess
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user
from app.core.database import Base, get_db
from app.json_patch import PatchPathError, apply_json_patch, compute_version_hash, resolve_json_path
from app.main import app
from app.models import (
    AgentPatchProposal,
    AgentRun,
    AgentStepLedger,
    AiTask,
    ArtifactEditMetric,
    MusicalFusionPlan,
    MusicalProject,
    TeacherPreferenceMemory,
)
from tests.test_harness_foundation import request
from tests.test_hybrid_rag import request as get
from tests.test_musical_fusion import valid_content


ROOT = "/api/director-agent"
RUNS = ROOT + "/runs"
PROPOSALS = ROOT + "/proposals"


class DirectorApiTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine(
            "sqlite+pysqlite:///:memory:", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.engine = engine
        self.sessions = sessionmaker(engine, expire_on_commit=False)
        self.user = uuid4()

        def session():
            with self.sessions() as db:
                yield db

        self.enterContext(
            patch.dict(
                app.dependency_overrides, {get_db: session, get_current_user: lambda: SimpleNamespace(id=self.user)}
            )
        )
        self.queue = self.enterContext(patch("redis.Redis.from_url")).return_value

    def create(self):
        status, headers, body = request(
            "POST", RUNS, {"mode": "project_bootstrap", "goal_input": {"theme": "山歌"}}, "director-test"
        )
        self.assertEqual(status, 202, body)
        self.assertEqual(headers[b"x-trace-id"], b"director-test")
        queue, raw = self.queue.rpush.call_args.args
        self.assertEqual(queue, "ai:director_agent")
        self.assertEqual(
            json.loads(raw),
            {
                "task_type": "director_agent.run",
                "run_id": body["id"],
                "task_id": body["task_id"],
                "trace_id": "director-test",
            },
        )
        return UUID(body["id"])

    def seed_proposals(self, changes):
        rid = self.create()
        draft = valid_content()
        with self.sessions.begin() as db:
            project = MusicalProject(
                title="山歌",
                theme="山歌",
                duration_minutes=10,
                actor_count=12,
                age_group="8-10",
                style_requirements="轻快",
            )
            db.add(project)
            db.flush()
            target = MusicalFusionPlan(
                project_id=project.id,
                script_id=uuid4(),
                content=draft,
                raw_model_info={"trace_id": "director-test", "prompt_version": "director_p4_v1"},
                title=draft["title"],
                related_scene=draft["related_scene"],
                actor_count=12,
                stage_space="教室",
                fusion_goal=draft["fusion_goal"],
            )
            db.add(target)
            db.flush()
            run = db.get(AgentRun, rid)
            run.project_id, run.status = project.id, "AWAITING_APPROVAL"
            ids = []
            for path, value, op in changes:
                proposal = AgentPatchProposal(
                    run_id=rid,
                    project_id=project.id,
                    idempotency_key=str(uuid4()),
                    target_type="musical_fusion_plan",
                    target_id=target.id,
                    target_title=target.title,
                    json_path=path,
                    operation=op,
                    base_version_hash=compute_version_hash(draft),
                    before_value=resolve_json_path(draft, path),
                    after_value=value,
                    rationale="现场观察",
                    citations=["SF-010"],
                )
                db.add(proposal)
                db.flush()
                ids.append(proposal.id)
        return rid, target.id, ids, draft

    def test_patch_engine_strict_paths_types_and_deep_copy(self):
        initial = {"acts": [{"dialogues": [{"line": "原文"}]}], "director_notes": ["一"]}
        updated = apply_json_patch(initial, "acts[0].dialogues[0].line", "replace", "新词")
        self.assertEqual(resolve_json_path(initial, "acts[0].dialogues[0].line"), "原文")
        self.assertEqual(resolve_json_path(updated, "acts[0].dialogues[0].line"), "新词")
        self.assertEqual(compute_version_hash(initial), compute_version_hash(dict(reversed(list(initial.items())))))
        for path in (
            "",
            "acts[-1]",
            "acts[01]",
            "acts[8]",
            "acts.__class__",
            "acts[0]x",
            "acts..name",
            "$",
            "acts[0].missing",
        ):
            with self.subTest(path=path), self.assertRaises(PatchPathError):
                resolve_json_path(initial, path)
        for path, op, value in (
            ("director_notes", "append", False),
            ("acts", "replace", 1),
            ("acts[0]", "append", "字"),
        ):
            with self.assertRaises(PatchPathError):
                apply_json_patch(initial, path, op, value)

    def test_two_disjoint_siblings_rebase_and_apply_metrics_atomically(self):
        rid, target, ids, draft = self.seed_proposals(
            [("title", "新题名", "replace"), ("rehearsal_notes", "复核队形间距", "append")]
        )
        for i, pid in enumerate(ids):
            status, _, body = request("POST", f"{PROPOSALS}/{pid}/apply")
            self.assertEqual((status, body.get("status")), (200, "ACCEPTED"), body)
            self.assertEqual(body["decided_by"], str(self.user))
            with self.sessions() as db:
                row = db.get(MusicalFusionPlan, target)
                self.assertEqual(row.content, draft)
                self.assertEqual(row.title, "新题名")
                if not i:
                    self.assertEqual(
                        db.get(AgentPatchProposal, ids[1]).base_version_hash,
                        compute_version_hash(row.edited_content),
                    )
                else:
                    self.assertIn("复核队形间距", row.edited_content["rehearsal_notes"])
                    self.assertEqual(db.get(AgentRun, rid).status, "SUCCEEDED")
                    metric = db.scalars(select(ArtifactEditMetric)).one()
                    self.assertEqual((metric.artifact_type, metric.trace_id), ("musical_fusion", "director-test"))
                    self.assertEqual(db.scalars(select(TeacherPreferenceMemory)).one().evidence_count, 1)
        self.assertEqual(request("POST", f"{PROPOSALS}/{ids[0]}/apply")[0], 409)

    def test_overlap_and_external_put_conflict_preserve_human_version(self):
        rid, target, ids, draft = self.seed_proposals(
            [
                ("segments[0].formation_suggestion", "一列", "replace"),
                ("segments[0].formation_suggestion", "半圆", "replace"),
                ("title", "提案标题", "replace"),
            ]
        )
        self.assertEqual(request("POST", f"{PROPOSALS}/{ids[0]}/apply")[0], 200)
        status, _, conflict = request("POST", f"{PROPOSALS}/{ids[1]}/apply")
        self.assertEqual((status, conflict["detail"]["current_value"]), (409, "一列"))
        edited = copy.deepcopy(draft)
        edited["title"] = "人工新题名"
        self.assertEqual(request("PUT", f"/api/musical-fusion-plans/{target}", {"edited_content": edited})[0], 200)
        status, _, conflict = request("POST", f"{PROPOSALS}/{ids[2]}/apply")
        self.assertEqual(status, 409)
        self.assertEqual(conflict["detail"]["current_hash"], compute_version_hash(edited))
        self.assertNotEqual(conflict["detail"]["expected_hash"], conflict["detail"]["current_hash"])
        with self.sessions() as db:
            self.assertEqual(db.get(AgentPatchProposal, ids[2]).status, "CONFLICT")
            self.assertEqual(db.get(MusicalFusionPlan, target).edited_content, edited)
            self.assertEqual(db.get(AgentRun, rid).status, "SUCCEEDED")

    def test_reject_and_revalidate_invalid_proposal(self):
        rid, target, ids, draft = self.seed_proposals([("segments", [], "replace")])
        self.assertEqual(request("POST", f"{PROPOSALS}/{ids[0]}/apply")[0], 422)
        status, _, body = request("POST", f"{PROPOSALS}/{ids[0]}/reject", {"reason": "保留高潮段"})
        self.assertEqual((status, body["decision_reason"], body["status"]), (200, "保留高潮段", "REJECTED"))
        with self.sessions() as db:
            self.assertIsNone(db.get(MusicalFusionPlan, target).edited_content)
            self.assertEqual(db.get(AgentRun, rid).status, "SUCCEEDED")

    def test_resume_conditions_filters_and_ordered_step_details(self):
        rid = self.create()
        path = f"{RUNS}/{rid}/resume"
        self.assertEqual(request("POST", path)[0], 409)
        with self.sessions.begin() as db:
            run = db.get(AgentRun, rid)
            task = db.get(AiTask, run.task_id)
            task.status, run.status = "RUNNING", "EXECUTING"
            task.lease_epoch, task.lease_expires_at = 1, datetime.utcnow() + timedelta(minutes=3)
            for index in (20, 10):
                db.add(
                    AgentStepLedger(
                        step_index=index, step_key=str(index), step_type="PLAN", status="COMPLETED", run_id=rid
                    )
                )
        self.assertEqual(request("POST", path)[0], 409)
        with self.sessions.begin() as db:
            db.get(AiTask, task.id).lease_expires_at = datetime.utcnow() - timedelta(seconds=1)
        self.assertEqual(request("POST", path)[0], 202)
        self.assertEqual(request("POST", path)[0], 409)
        self.assertEqual([s["step_index"] for s in request("GET", f"{RUNS}/{rid}")[2]["steps"]], [10, 20])
        self.assertEqual(len(get("GET", RUNS + "?mode=project_bootstrap&status=PLANNING")[1]), 1)
        self.assertEqual(get("GET", RUNS + "?project_id=" + str(uuid4()))[1], [])
        with self.sessions() as db:
            self.assertEqual(db.get(AiTask, task.id).retry_count, 1)
            self.assertIsNone(db.get(AiTask, task.id).lease_expires_at)

    @unittest.skipUnless(os.getenv("DIRECTOR_TEST_WORKER_PYTHON"), "设置 Worker 解释器路径可运行双端进程内存库联调")
    def test_api_resume_continues_the_actual_worker_dag(self):
        # 两个服务均使用名为 app 的包。以 sqlite3 内存镜像在独立解释器间传递事务结果，
        # 可以经过真正的 HTTP 路由和 Worker 调度，同时无需外部网络或共享磁盘数据库。
        rid = self.create()
        script = """
import sys
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.config import WorkerSettings
from app.database import Base
from app.director_agent import DirectorAgentRunner
from app.llm_client import LLMClient
from app.models import AgentRun
from uuid import UUID
engine = create_engine('sqlite+pysqlite:///:memory:')
with engine.connect() as conn:
    conn.connection.driver_connection.deserialize(sys.stdin.buffer.read())
sessions = sessionmaker(engine, expire_on_commit=False)
rid = UUID(sys.argv[1])
with sessions() as db:
    tid = db.get(AgentRun, rid).task_id
runner = DirectorAgentRunner(LLMClient(WorkerSettings(llm_mock_mode=True, rag_embedding_provider='mock_hash')), sessions)
original = runner.model.respond
def respond(action, *args):
    if sys.argv[2] == 'fail' and action == 'musical_fusion_plan':
        raise RuntimeError('injected interruption')
    if sys.argv[2] == 'resume' and action in ('plan', 'musical_script', 'song_adaptation'):
        raise AssertionError('completed step ran twice')
    return original(action, *args)
with patch.object(runner.model, 'respond', side_effect=respond):
    try:
        runner.run(tid, rid)
    except RuntimeError as exc:
        if sys.argv[2] != 'fail' or str(exc) != 'injected interruption':
            raise
with engine.connect() as conn:
    sys.stdout.buffer.write(conn.connection.driver_connection.serialize())
"""

        def consume(attempt):
            with self.engine.connect() as conn:
                sqlite = conn.connection.driver_connection
                result = subprocess.run(
                    [os.environ["DIRECTOR_TEST_WORKER_PYTHON"], "-c", script, str(rid), attempt],
                    input=sqlite.serialize(),
                    cwd=Path(__file__).resolve().parents[2] / "worker",
                    capture_output=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
                sqlite.deserialize(result.stdout)

        consume("fail")
        self.assertEqual(request("GET", f"{RUNS}/{rid}")[2]["status"], "FAILED")
        self.assertEqual(request("POST", f"{RUNS}/{rid}/resume")[0], 202)
        consume("resume")
        self.assertEqual(request("GET", f"{RUNS}/{rid}")[2]["status"], "SUCCEEDED")
        with self.sessions() as db:
            job = db.get(AiTask, db.get(AgentRun, rid).task_id)
            self.assertEqual((job.status, job.lease_epoch, job.lease_expires_at), ("SUCCESS", 2, None))

    def test_queue_failure_can_resume_and_all_six_routes_require_auth(self):
        self.queue.rpush.side_effect = RedisConnectionError("离线")
        status, _, body = request("POST", RUNS, {"mode": "project_bootstrap", "goal_input": {"theme": "山歌"}})
        self.assertEqual(status, 503)
        self.queue.rpush.side_effect = None
        rid = body["detail"]["run_id"]
        self.assertEqual(request("POST", f"{RUNS}/{rid}/resume")[0], 202)
        del app.dependency_overrides[get_current_user]
        count = 0
        for path, methods in app.openapi()["paths"].items():
            if not path.startswith(ROOT):
                continue
            for method, op in methods.items():
                count += 1
                self.assertIn({"BearerAuth": []}, op["security"])
                self.assertIn("编导", op["summary"])
                actual = path.replace("{run_id}", rid).replace("{proposal_id}", str(uuid4()))
                self.assertEqual(
                    request(
                        method.upper(),
                        actual,
                        {"mode": "project_bootstrap", "goal_input": {"theme": "山歌"}}
                        if method == "post" and path == RUNS
                        else None,
                    )[0],
                    401,
                )
        self.assertEqual(count, 6)
