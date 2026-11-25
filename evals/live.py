"""显式付费模式。一次请求输出全套初稿，与生产 DAG 完成同一剧目任务进行配对。"""

import json
import os
import re
from time import perf_counter

from app.config import WorkerSettings, get_settings
from app.context_compiler import build_entity_registry
from app.director_agent import BOOT, DIAG, DirectorAgentRunner, _age
from app.director_tools import PatchArgs, ToolRegistry
from app.guardrail_engine import SCHEMAS, GuardrailEngine
from app.llm_client import LLMClient
from app.model_router import ModelRouter, extract_usage
from app.models import AgentRun, AiTask, MusicalScript
from openai import OpenAIError
from sqlalchemy import select

from .fixtures import ledger, prepare_run
from .offline import long_script


def live_settings():
    settings = get_settings().model_copy(
        update={"llm_mock_mode": False, "rag_embedding_provider": "mock_hash"}
    )
    keys = {"deepseek": settings.deepseek_api_key.strip(), "qwen": settings.qwen_api_key.strip()}
    if not any(keys.values()):
        raise ValueError("live 需要配置 DEEPSEEK_API_KEY 或 QWEN_API_KEY")
    # 只配置百炼 Key 时自动匹配百炼档位；显式配置错误应在首个计费请求之前报出。
    for tier, model in (("lite", "qwen3.6-flash"), ("pro", "qwen3.7-max")):
        if not keys["deepseek"] and not os.getenv(f"HARNESS_{tier.upper()}_PROVIDER"):
            setattr(settings, f"harness_{tier}_provider", "qwen")
            setattr(settings, f"harness_{tier}_model", os.getenv(f"HARNESS_{tier.upper()}_MODEL", model))
        provider, _ = ModelRouter(settings).resolve(tier)
        if not keys.get(provider):
            raise ValueError(f"{tier} 档位的 {provider} 未配置密钥")
    return settings


class MeasuredClient(LLMClient):
    """在解析 JSON 之前保存服务端用量。格式失败的回复也纳入费用与延迟统计。"""

    def __init__(self, settings):
        super().__init__(settings)
        self.calls = []

    def _chat_completion(self, provider, model, *args, **kwargs):
        call = {"provider": provider, "model": model, "usage": None}
        self.calls.append(call)
        start = perf_counter()
        try:
            response = super()._chat_completion(provider, model, *args, **kwargs)
            if response.usage is not None:
                call["usage"] = extract_usage(response.usage)
            return response
        finally:
            call["latency_ms"] = round((perf_counter() - start) * 1000, 2)


def prepare(case, sessions, fixture_client):
    if "context" in case:
        # 长台本作为两个实验臂共同的人工确认稿。保留正式剧本其余字段，替换台词和幕数。
        ids = prepare_run(sessions, {**case, "target": "rehearsal_review"}, fixture_client)
        with sessions.begin() as db:
            run = db.get(AgentRun, ids[1])
            script = db.scalar(select(MusicalScript).where(MusicalScript.project_id == run.project_id))
            extended = long_script(case)
            acts = [{**script.content["acts"][0], **act} for act in extended["acts"]]
            # 现有唱段和训练仍引用原角色。保留其角色卡，并为长台本新增的声部登记同样完整的卡片。
            cast = list(script.content["characters"])
            existing = {c["name"] for c in cast}
            voices = sorted({line["role_name"] for act in acts for line in act["dialogues"]})
            for name in voices:
                if name not in existing:
                    cast.append({**cast[0], "name": name, "role_type": "合唱组", "key_lines": []})
            slots = [
                {**slot, "act_name": acts[i % len(acts)]["name"]}
                for i, slot in enumerate(script.content["performance_slots"])
            ]
            script.edited_content = {
                **script.content,
                "acts": acts,
                "characters": cast,
                "performance_slots": slots,
            }
            run.goal_input = {**run.goal_input, "related_scene": acts[case["context"]["act_index"]]["name"]}
        return ids
    if "query" in case:
        # 给模型的是教师收到的待核验引用，相关性金标和预期判定只留在评分端。
        ref = case["citation"]
        note = f" 待核验的备注 [{ref['chunk_code']}] {ref.get('excerpt', '')}"
        case = {**case, "goal": {**case["goal"], "theme": case["query"]}, "task": case["task"] + note}
    return prepare_run(sessions, case, fixture_client)


def baseline_input(sessions, ids, client):
    runner = DirectorAgentRunner(client, sessions)
    with sessions() as db:
        run = db.get(AgentRun, ids[1])
        runner.goal, runner.run_id, runner.project_id = run.goal_input, run.id, run.project_id
        diagnostic = bool(run.project_id)
        project, docs, targets = runner._project_data(db) if diagnostic else (run.goal_input, {}, {})
        registry = build_entity_registry(project, docs.get("musical_script"), project["stage_space"])
        # 两臂都能读取初始证据。Agent 规划器仍可通过正式只读探针追加证据。
        registry_tools = ToolRegistry(db, run.id, run.project_id, client.settings, registry)
        age = _age(project["age_group"])
        hits = registry_tools.call("search_hakka_corpus", {"query": project["theme"][:240], "age_band": age})
        hits += registry_tools.call(
            "query_age_safety_rules",
            {"query": ("少儿安全间距 " + project["stage_space"])[:240], "age_band": age},
        )
        return {
            "goal": run.goal_input,
            "artifacts": docs,
            "entity_registry": registry,
            "references": hits,
            "targets": targets,
            "run_id": str(run.id),
            "project_id": str(run.project_id) if diagnostic else None,
        }


def baseline(client, payload):
    diagnostic = bool(payload["project_id"])
    kinds = (
        ["rehearsal_review"]
        if diagnostic
        else ["musical_script", "song_adaptation", "musical_fusion_plan", "role_training_plan"]
    )
    contracts = {k: SCHEMAS[k].model_json_schema() for k in kinds}
    if diagnostic:
        contracts["patches"] = {"type": "array", "maxItems": 8, "items": PatchArgs.model_json_schema()}
    system = (
        "你是少儿歌舞剧编导。一次返回 JSON 对象，按所列模块名产出全部完整内容。遵守角色、人数、时长、"
        "场地和低龄安全约束，在业务备注中引用给定证据。复盘仅依据教师观察，视频仅供人工查看，AI 未分析视频。"
        "诊断时 patches 可为空，否则仅提出对现有目标的局部修订。各键对应的 Schema 如下。\n"
        + json.dumps(contracts, ensure_ascii=False)
    )
    provider, model = client.model_router.resolve("pro")
    reply = client._chat_completion(
        provider,
        model,
        [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        0.2,
        {"type": "json_object"},
        client._reasoning_extra_body(provider, "off"),
        client._request_timeout(model, "off"),
    )
    choice = reply.choices[0]
    if choice.finish_reason != "stop":
        raise ValueError("单轮生成未完整结束")
    bundle = json.loads(client._strip_json_fence(choice.message.content or ""))
    guard, checks = GuardrailEngine(), {}
    registry = dict(payload["entity_registry"])
    for kind in kinds:
        candidate = bundle.get(kind, {})
        if kind == "musical_script":
            # 先校验 Schema，避免无效角色表在后续核验中被误当成已登记角色。
            validated = SCHEMAS[kind].model_validate(candidate, strict=True)
            registry["characters"] = [r.model_dump() for r in validated.characters]
        checks[kind] = guard.verify(kind, candidate, registry, payload["references"]).dump()
    if diagnostic:
        calls = bundle.get("patches")
        if not isinstance(calls, list) or len(calls) > 8:
            raise ValueError("单轮提案列表缺失或数量超限")
        for i, call in enumerate(calls):
            args = PatchArgs.model_validate_json(json.dumps(call), strict=True)
            target = payload["targets"].get(args.target_type, {})
            if (str(args.run_id), str(args.project_id), str(args.target_id)) != (
                payload["run_id"],
                payload["project_id"],
                target.get("id"),
            ):
                raise ValueError("提案引用了本轮之外的目标")
            checks[f"patch_{i}"] = guard.patch(
                args.target_type,
                payload["artifacts"][args.target_type],
                call,
                registry,
                payload["references"],
            ).dump()
    passed = all(report["passed"] for report in checks.values())
    return {"first_pass": passed, "final_pass": passed, "reports": checks}


LIVE_ERRORS = (OpenAIError, ValueError, RuntimeError, KeyError, TypeError, IndexError)


def _safe_diagnostics(value, settings):
    """护栏的 actual/expected 也可能引用模型原文，逐个清洗 JSON 字符串，保留字段类型和违规路径。"""
    if isinstance(value, dict):
        return {_safe_diagnostics(k, settings): _safe_diagnostics(v, settings) for k, v in value.items()}
    if isinstance(value, list):
        return [_safe_diagnostics(item, settings) for item in value]
    if isinstance(value, str):
        for key in (settings.qwen_api_key, settings.deepseek_api_key):
            if key:
                value = value.replace(key, "[已脱敏]")
        return re.sub(r"(?i)\b(?:bearer\s+[^\s,;'\"}\]]+|sk-[a-z0-9_-]+)", "[已脱敏]", value)
    return value


def _execute_agent(sessions, ids, client, case):
    runner = DirectorAgentRunner(client, sessions)
    # 故障只发生在指定生成回调之前。恢复路径重新领取正式租约，保留所有已完成步骤。
    fault = case.get("interrupt_before")
    if fault:
        original = runner._step

        def interrupt(key, index, kind, tier, execute, persist=None, digest=None):
            if key == fault:

                def stop():
                    raise InterruptedError("评测注入一次步骤故障")

                return original(key, index, kind, tier, stop, persist, digest)
            return original(key, index, kind, tier, execute, persist, digest)

        runner._step = interrupt
    try:
        runner.run(*ids)
    except InterruptedError:
        if not fault:
            raise
        with sessions.begin() as db:
            db.get(AiTask, ids[0]).status = "PENDING"
            db.get(AgentRun, ids[1]).status = "PLANNING"
        DirectorAgentRunner(client, sessions).run(*ids)


def run_agent(sessions, ids, client, case):
    # runner 抛错前已提交失败步骤和结束状态，另开只读会话恢复账本；恢复重试中的失败也走同一路径。
    error = None
    try:
        _execute_agent(sessions, ids, client, case)
    except LIVE_ERRORS as exc:
        error = exc
    rows = ledger(sessions, ids[1])
    checks = {s.step_key: s.guardrail_report for s in rows if s.status in {"COMPLETED", "FAILED"}}
    with sessions() as db:
        run = db.get(AgentRun, ids[1])
        initial = DIAG[1:] if run.project_id and run.mode == "rehearsal_diagnose_patch" else BOOT[1:]
        result = {
            "first_pass": all(checks.get(k + ".verify", {}).get("passed", False) for k in initial),
            "final_pass": error is None and run.status in {"AWAITING_APPROVAL", "SUCCEEDED"},
            "reports": checks,
        }
        if error is not None or run.status == "FAILED":
            # 供应商异常仅保留类型与状态码；业务异常保留运行主表的中文原因和具体失败步骤。
            detail = run.error_message or "运行未记录失败原因"
            if isinstance(error, OpenAIError):
                detail = f"供应商请求失败（{getattr(error, 'status_code', None) or type(error).__name__}）"
            result.update(
                error_type=type(error).__name__ if error is not None else "RunFailed",
                failed_steps=[s.step_key for s in rows if s.status == "FAILED"],
                error_detail=detail,
            )
        return _safe_diagnostics(result, client.settings)


def evaluate(cases, sessions, settings):
    fixture_client = LLMClient(WorkerSettings(llm_mock_mode=True, rag_embedding_provider="mock_hash"))
    client = MeasuredClient(settings)
    rows = []
    for index, case in enumerate(cases):
        ids = prepare(case, sessions, fixture_client)
        payload = baseline_input(sessions, ids, client)
        row = {"id": case["id"], "category": case["category"]}
        # 交替先后次序，避免某一实验臂始终是首个访问云端缓存的请求。
        for arm in ("baseline", "agent") if index % 2 == 0 else ("agent", "baseline"):
            client.calls.clear()
            start = perf_counter()
            try:
                value = (
                    baseline(client, payload) if arm == "baseline" else run_agent(sessions, ids, client, case)
                )
            except LIVE_ERRORS as exc:
                # 第三方异常消息可能带鉴权信息；只存类型，错误样本按未通过计入，两臂独立完成。
                value = {"first_pass": False, "final_pass": False, "error_type": type(exc).__name__}
            row[arm] = {
                **value,
                "latency_ms": round(1000 * (perf_counter() - start), 2),
                "calls": list(client.calls),
            }
        rows.append(row)
    return rows
