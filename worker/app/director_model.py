"""编导专用模型协议：真实调用使用编译后的消息；离线模式复用既有五类业务示例。"""

import json

from app.director_tools import ToolRegistry
from app.guardrail_engine import NOTES
from app.model_router import extract_usage


MAX_PLAN_PROBES = 4

METHODS = {
    "musical_script": "generate_musical_script",
    "song_adaptation": "generate_song_adaptation",
    "musical_fusion_plan": "generate_musical_fusion",
    "role_training_plan": "generate_role_training",
    "rehearsal_review": "generate_rehearsal_review",
}


class DirectorModel:
    def __init__(self, client):
        self.client = client
        self.router = client.model_router

    def respond(self, action, compiled, tier, inputs):
        """inputs 仅供离线生成器使用，真实模型只能看见 ContextCompiler 实际交付的消息。"""

        if self.client.settings.llm_mock_mode:
            return self._mock(action, compiled, tier, inputs), extract_usage(None)
        provider, model = self.router.resolve(tier)
        tools = None
        if action == "patches":
            tools = [s for s in ToolRegistry.schemas() if s["function"]["name"] == "propose_artifact_patch"]
        elif action == "plan":
            # 首次规划可追加一批只读探针，第二次规划只允许输出 JSON。
            tools = [s for s in ToolRegistry.schemas() if s["function"]["name"] in inputs["read_tools"]]
        response = self.client._chat_completion(
            provider,
            model,
            compiled["messages"],
            0.2,
            None if tools else {"type": "json_object"},
            self.client._reasoning_extra_body(provider, "off"),
            self.client._request_timeout(model, "off"),
            tools=tools,
        )
        choice = response.choices[0]
        if choice.finish_reason in {"length", "content_filter"}:
            raise ValueError("编导模型输出未完成")
        if getattr(choice.message, "tool_calls", None):
            allowed = {schema["function"]["name"] for schema in tools or []}
            calls = []
            # 原生工具调用也先截断，预算之外的参数既不解析也不执行。提案仍逐条核验。
            tool_calls = choice.message.tool_calls
            if action == "plan":
                tool_calls = tool_calls[:MAX_PLAN_PROBES]
            for call in tool_calls:
                if call.function.name not in allowed:
                    raise ValueError("当前阶段返回了未授权工具")
                args = json.loads(call.function.arguments)
                calls.append(args if action == "patches" else {"name": call.function.name, "arguments": args})
            result = {"calls" if action == "patches" else "probes": calls}
        elif action == "patches":
            if json.loads(self.client._strip_json_fence(choice.message.content or "{}")) != {"calls": []}:
                raise ValueError("未返回工具调用或明确的空提案清单")
            result = {"calls": []}
        else:
            result = json.loads(self.client._strip_json_fence(choice.message.content or ""))
        if not isinstance(result, dict):
            raise ValueError("编导模型必须返回结构化对象")
        return result, extract_usage(response.usage)

    def _mock(self, action, compiled, tier, inputs):
        if action in {"plan", "final_plan"}:
            return {"focus": inputs["focus"], "act_index": inputs.get("act_index", 0)}
        if action == "patches":
            codes = compiled["context_metrics"]["rag_chunk_codes"]
            return {
                "calls": [
                    {**call, "citations": [f"[{codes[0]}]"] if codes else []} for call in inputs["suggestions"]
                ]
            }
        if action == "revise":
            edits = []
            for field in inputs["fields"]:
                path, current, expected = field["json_path"], field["value"], field["expected"]
                code = field["code"]
                if code == "DURATION":
                    value = expected
                elif code == "CHARACTER":
                    value = "全体"
                elif code == "CAPACITY":
                    value = expected
                elif code == "FORMATION_SIZE":
                    value = f"全组共 {expected} 人，依次走到自己的地标。"
                elif code == "UNSAFE_ACTION":
                    value = "原地踏步并保持一臂间距。"
                elif code in {"VIDEO_CLAIM", "VIDEO_NOTICE"}:
                    value = "视频仅供人工查看，AI 未分析视频；请教师记录现场观察。"
                elif code == "CITATION":
                    quote = f"教学依据 [{expected[0]}]" if expected else "本轮未检索到依据，请教师复核。"
                    value = [quote] if isinstance(current, list) else quote
                elif code in {"PATCH_PATH", "PATCH_ARGS", "PATCH_SCHEMA"} and isinstance(expected, dict):
                    value = expected["suggested_call"]
                else:
                    raise ValueError("离线示例缺少此违规的局部修复策略")
                edits.append({"json_path": path, "value": value})
            return {"edits": edits}

        doc, _ = getattr(self.client, METHODS[action])({**inputs, "model_tier": tier})
        if action == "musical_script":
            # 原教案示例按十分钟编排；按本项目配额拆成三幕。
            total = inputs["duration_minutes"]
            for i, act in enumerate(doc["acts"]):
                act["duration_minutes"] = total // 3 + int(i < total % 3)
        if action == "musical_fusion_plan":
            name = next((r["name"] for r in inputs.get("cast", []) if r["role_type"] == "主角"), "全体")
            for segment in doc["segments"]:
                segment["singing_roles"] = [name if r in {"主角", "领唱"} else r for r in segment["singing_roles"]]
        codes = compiled["context_metrics"]["rag_chunk_codes"]
        if codes:
            doc[NOTES[action]].append(f"教学依据 [{codes[0]}]")
        return doc
