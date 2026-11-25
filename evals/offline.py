"""测量本地召回、上下文、首稿与修复、故障重放。使用生产步骤执行器及真实 SQLite 事务。"""

import hashlib
from dataclasses import asdict

from app.config import WorkerSettings
from app.context_compiler import ContextCompiler, project_scene_slice
from app.director_agent import SYSTEM, DirectorAgentRunner
from app.director_tools import ToolRegistry
from app.json_patch import apply_json_patch
from app.llm_client import LLMClient
from app.models import AgentRun, AiTask
from app.rag.citations import verify_citations
from app.rag.retriever import HybridRetriever

from .fixtures import bootstrap_goal, create_run, grade_stage, ledger, prepare_run


def retrieval_probe(case, db, settings):
    # 两个通道各最多 15 条，取满并集后分别恢复生产排序，统一在前 15 名内计算首个相关排名。
    hits = HybridRetriever(db, settings).search(case["query"], top_k=30)
    ranks = {"hybrid": [h.chunk_code for h in hits]}
    for arm in ("dense", "sparse"):
        field = arm + "_score"
        candidates = [h for h in hits if getattr(h, field) is not None]
        ranks[arm] = [
            h.chunk_code for h in sorted(candidates, key=lambda h: (-getattr(h, field), h.chunk_code))
        ]
    expected = set(case["expected_codes"])
    metrics = {}
    for arm, ranked in ranks.items():
        top = ranked[:15]
        first = next((i for i, code in enumerate(top, 1) if code in expected), None)
        metrics[arm] = {
            "codes": top,
            "recall_at_3": len(expected.intersection(top[:3])) / len(expected),
            "reciprocal_rank": 1 / first if first else 0,
        }
    citation = case["citation"]
    ref = {k: v for k, v in citation.items() if k != "kind"}
    result = verify_citations({"citations": [ref]}, [asdict(h) for h in hits[:3]])
    return {"retrieval": metrics, "citation": {**result, "kind": citation["kind"]}}


def long_script(case):
    """按样本规模展开带角色、幕次和走位的台本，各幕可被独立投影。"""
    spec = case["context"]
    voices = ("领唱", "旁白", "回应组")
    lines = ("听末拍再接下一句。", "我们沿着禾坪外侧入场。", "看见领唱举手才回应。", "尾音落下，一起站定。")
    acts = []
    for act in range(spec["acts"]):
        dialogues = [
            {
                "role_name": voices[j % 3],
                "line": f"第{act + 1}幕第{j + 1}句，" + lines[(j + act) % 4],
                "stage_direction": f"第{j // 3 + 1}轮从地标{(act + j) % 8 + 1}走向本组等候区。",
            }
            for j in range(spec["lines"])
        ]
        acts.append(
            {
                "name": f"第{act + 1}幕",
                "duration_minutes": 2,
                "dialogues": dialogues,
                "narrator_text": f"这一幕讲述{case['goal']['theme']}。",
            }
        )
    return {"title": case["goal"]["theme"], "acts": acts}


def context_probe(case):
    spec = case["context"]
    script = long_script(case)
    registry = {"duration_minutes": 2 * spec["acts"], "actor_count": case["goal"]["actor_count"]}
    results = []
    for index in (spec["act_index"], (spec["act_index"] + 1) % len(script["acts"])):
        instruction = case["task"].replace(f"第 {spec['act_index'] + 1} 幕", f"第 {index + 1} 幕")
        request = {"task": instruction, "act_index": index, "target_roles": [spec["role"]]}
        scene = project_scene_slice(script, act_index=index, target_roles=request["target_roles"])
        compiled = ContextCompiler.compile_messages(
            static_system_prompt=SYSTEM,
            tool_schemas=ToolRegistry.schemas(),
            entity_registry=registry,
            scene_slice={**request, "script": scene},
            raw_baseline_payload={"entity_registry": registry, **request, "script": script},
        )
        metric = compiled["context_metrics"]
        # 独立从真正发给模型的 system 文本计算指纹，不依赖编译器自报的一致性。
        results.append(
            {
                **metric,
                "observed_prefix": hashlib.sha256(compiled["messages"][0]["content"].encode()).hexdigest(),
            }
        )
    return {"context": results}


class ObservedRunner(DirectorAgentRunner):
    """调用仍经过生产账本；分别观测“访问步骤”和“回调真正执行”，区分重放与重新生成。"""

    def __init__(self, client, sessions, case):
        super().__init__(client, sessions)
        self.visited, self.executed, self.calls = [], [], []
        self.fault = case.get("interrupt_before")
        respond = self.model.respond

        def observe(action, compiled, tier, inputs):
            self.calls.append(action)
            candidate, usage = respond(action, compiled, tier, inputs)
            if action == case["target"] and (change := case.get("mutation")):
                candidate = apply_json_patch(candidate, change["path"], "replace", change["value"])
            # 首次局部回复若仍保留原值，必须由正式复检识别，再进入第二轮。
            if action == "revise" and case.get("incomplete_first_repair") and self.calls.count("revise") == 1:
                candidate["edits"][0]["value"] = inputs["fields"][0]["value"]
            if action == "patches" and case.get("patch_mutation"):
                candidate["calls"][0]["json_path"] = case["patch_mutation"]
            return candidate, usage

        self.model.respond = observe

    def _step(self, key, index, kind, tier, execute, persist=None, digest=None):
        self.visited.append(key)

        def observed():
            self.executed.append(key)
            if self.fault == key:
                self.fault = None
                raise InterruptedError("评测注入一次步骤故障")
            return execute()

        return super()._step(key, index, kind, tier, observed, persist, digest)


def checkpoint_probe(case, client, sessions):
    task, rid = create_run(sessions, bootstrap_goal(case))
    runner = ObservedRunner(client, sessions, case)
    try:
        runner.run(task, rid)
    except InterruptedError:
        pass
    else:
        raise AssertionError("故障注入点未执行")
    eligible = {s.step_key for s in ledger(sessions, rid) if s.status == "COMPLETED"}
    before = list(runner.calls)
    with sessions.begin() as db:
        db.get(AiTask, task).status = "PENDING"
        db.get(AgentRun, rid).status = "PLANNING"
    runner.executed.clear()
    runner.visited.clear()
    runner.calls.clear()
    runner.run(task, rid)
    # 从空账本完整重跑同一目标，直接计数模型回调作为无断点重试的分母。
    clean = ObservedRunner(client, sessions, {**case, "interrupt_before": None})
    clean.run(*create_run(sessions, bootstrap_goal(case)))
    skipped = eligible.intersection(runner.visited).difference(runner.executed)
    return {
        "resume": {
            "eligible": sorted(eligible),
            "skipped": sorted(skipped),
            "retry_executed": runner.executed,
            "first_calls": before,
            "retry_calls": runner.calls,
            "cold_retry_calls": clean.calls,
        }
    }


def evaluate(cases, sessions):
    settings = WorkerSettings(llm_mock_mode=True, rag_embedding_provider="mock_hash")
    client = LLMClient(settings)
    rows = []
    for case in cases:
        if "query" in case:
            with sessions() as db:
                result = retrieval_probe(case, db, settings)
        elif "context" in case:
            result = context_probe(case)
        elif "interrupt_before" in case:
            result = checkpoint_probe(case, client, sessions)
        else:
            task, rid = prepare_run(sessions, case, client)
            runner = ObservedRunner(client, sessions, case)
            error = None
            try:
                runner.run(task, rid)
            except ValueError as exc:
                error = str(exc)
            steps = ledger(sessions, rid)
            result = {"guard": grade_stage(steps, case["target"]), "run_error": error}
            if "patch_mutation" in case:
                result["patch_reports"] = [
                    s.guardrail_report
                    for s in steps
                    if s.guardrail_report and s.step_key.startswith("propose_cross_module_patches.")
                ]
        rows.append({"id": case["id"], "category": case["category"], **result})
    return rows
