"""三段式编导上下文编译器。后端和 Worker 独立打包，保持输入、消息和字节统计一致。"""

import hashlib
import json
import re
from collections.abc import Mapping


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _get(record, key, default=None):
    return record.get(key, default) if isinstance(record, Mapping) else getattr(record, key, default)


def build_entity_registry(project, script_content, stage_space="") -> dict:
    """从项目约束和 M01 正文建立锚点。只投影白名单字段，保留原始角色名与幕次配额。"""

    script_content = script_content or {}
    return {
        "characters": [{"name": r["name"], "role_type": r.get("role_type", "")}
                       for r in script_content.get("characters", [])],
        "actor_count": _get(project, "actor_count"), "duration_minutes": _get(project, "duration_minutes"),
        "acts": [{"name": a["name"], "duration_minutes": a.get("duration_minutes")} for a in script_content.get("acts", [])],
        "age_group": _get(project, "age_group", ""), "stage_space": stage_space or _get(project, "stage_space", ""),
        "forbidden_content": _get(project, "forbidden_content", ""),
    }


def _scene_matches(label, name):
    """前端可传完整幕名、幕次或副标题，按冒号拆开的名称组成部分匹配。"""

    if not label or not name:
        return False
    def parts(value):
        return {part.strip() for part in [value, *re.split(r"[:：·]", value)] if part.strip()}

    # 两幕可能同名；当双方都含幕序时，幕序优先于相同副标题。
    order = r"第([一二三四五六七八九十百零〇两\d]+)幕"
    left, right = re.search(order, label), re.search(order, name)
    if left and right:
        return left.group(1) == right.group(1)
    return bool(parts(label) & parts(name))


def project_scene_slice(script_content, *, related_scene="", act_index=None, target_roles=None,
                        fusion_content=None, role_training_content=None) -> dict:
    """幕序从零计；同时提供幕次与角色时取交集。无对应幕次时不会回退到整个剧本。"""

    script_content = script_content or {}
    roles = {target_roles} if isinstance(target_roles, str) else set(target_roles or ())
    selected, present = [], set()
    for index, act in enumerate(script_content.get("acts", [])):
        if act_index is not None and index != act_index:
            continue
        if related_scene and not _scene_matches(related_scene, act["name"]):
            continue
        lines = [line for line in act.get("dialogues", []) if not roles or line["role_name"] in roles]
        narrator = act.get("narrator_text", "") if not roles or "旁白" in roles else ""
        if roles and not lines and not narrator and act_index is None and not related_scene:
            continue
        present.update(line["role_name"] for line in lines)
        selected.append({"name": act["name"], "duration_minutes": act.get("duration_minutes"),
                         "dialogues": [{k: line[k] for k in ("role_name", "line", "stage_direction") if k in line}
                                       for line in lines], "narrator_text": narrator})
    scenes = [act["name"] for act in selected]
    slots = [{k: slot[k] for k in ("act_name", "slot_type", "description", "suggested_duration", "notes") if k in slot}
             for slot in script_content.get("performance_slots", [])
             if any(_scene_matches(slot.get("act_name"), name) for name in scenes)]
    fusion = fusion_content or {}
    segments = []
    constrained = act_index is not None or bool(related_scene)
    for segment in fusion.get("segments", []):
        scene = segment.get("act_name") or segment.get("related_scene") or fusion.get("related_scene")
        if (constrained or (scene and not roles)) and not any(_scene_matches(scene, name) for name in scenes):
            continue
        if roles and not roles.intersection(segment.get("singing_roles", [])):
            continue
        present.update(segment.get("singing_roles", []))
        segments.append({k: segment[k] for k in ("segment_no", "story_content", "music_position", "singing_roles",
                         "dance_form", "formation_suggestion", "transition_note", "safety_note") if k in segment})
    role_items = []
    for item in (role_training_content or {}).get("role_tasks", []):
        if constrained and not scenes:
            continue
        if (roles or constrained) and item["role_name"] not in (roles or present):
            continue
        role_items.append({k: item[k] for k in ("role_name", "role_type", "line_focus", "singing_focus", "dance_focus",
                                                "blocking_tips", "daily_tasks", "teacher_checkpoints") if k in item})
    return {"acts": selected, "performance_slots": slots, "fusion_segments": segments, "role_tasks": role_items}


def _fit_json(value, budget):
    """保留可解析的 JSON 子树；预算按转义后的字符数扣减，超长文本仅保留能放入的前缀。"""

    if len(_json(value)) <= budget:
        return value
    if isinstance(value, str) and budget >= 3:
        low, high = 0, min(len(value), budget)
        while low < high:
            mid = (low + high + 1) // 2
            if len(_json(value[:mid] + "…")) <= budget:
                low = mid
            else:
                high = mid - 1
        return value[:low] + "…"
    if not isinstance(value, (list, dict)) or budget < 2:
        return None
    mapping = isinstance(value, dict)
    result = {} if mapping else []
    remaining = budget - 2
    for key, child in (value.items() if mapping else enumerate(value)):
        overhead = int(bool(result)) + (len(_json(key)) + 1 if mapping else 0)
        if remaining < overhead + 1:
            break
        fitted = _fit_json(child, remaining - overhead)
        if fitted is None and child is not None:
            continue
        cost = overhead + len(_json(fitted))
        if cost > remaining:
            continue
        if mapping:
            result[key] = fitted
        else:
            result.append(fitted)
        remaining -= cost
    return result


def compile_messages(*, static_system_prompt, tool_schemas=None, entity_registry, preferences=None,
                     active_issues=None, scene_slice, rag_hits=None, raw_baseline_payload=None,
                     max_dynamic_chars=6000) -> dict:
    """构造静态前缀、稳定锚点、动态切片三条消息。压缩率表示相对原始消息节省的字节比例。

    基线与编译结果均计入相同 system 前缀及消息封装，统一按紧凑 JSON 的 UTF-8 字节计量。
    动态预算只作用于第三条消息的正文，引用码与实际放入消息的证据一一对应。
    """

    prefix = static_system_prompt
    if tool_schemas is not None:
        tools = sorted(tool_schemas, key=_json) if isinstance(tool_schemas, list) else tool_schemas
        prefix += "\n\n工具定义\n" + _json(tools)
    system = {"role": "system", "content": prefix}
    prefs = sorted((p for p in preferences or [] if _get(p, "confidence", 0) >= 0.55),
                   key=lambda p: (-_get(p, "confidence"), _get(p, "preference_key")))[:3]
    priority = {"REGRESSED": 0, "OPEN": 1, "IMPROVING": 2}
    issues = sorted((i for i in active_issues or [] if _get(i, "status") in priority),
                    key=lambda i: (priority[_get(i, "status")], _get(i, "issue_code")))
    anchor = {"entity_registry": entity_registry,
              "preferences": [{k: _get(p, k) for k in ("preference_key", "rule_text")} for p in prefs],
              "active_issues": [{"issue_code": _get(i, "issue_code"), "status": _get(i, "status"),
                                "summary": _get(i, "summary", "")[:160]} for i in issues]}
    evidence = []
    for hit in rag_hits or []:
        code, content = _get(hit, "chunk_code", ""), _get(hit, "content", "")
        if re.fullmatch(r"(HK|SF|EX)-[0-9]{3}", code) and content:
            evidence.append((code, f"[{code}] {content}"))
    original = {"scene_slice": scene_slice, "rag_hits": [block for _, block in evidence]}
    dynamic = _json(original)
    budget = max(0, max_dynamic_chars)
    truncated = len(dynamic) > budget
    codes = [code for code, _ in evidence]
    if truncated:
        # 先为证据留部分空间。每条引文完整放入或整体跳过，避免丢掉否定词或切断引用编号。
        empty = {"scene_slice": {}, "rag_hits": []}
        remaining = budget - len(_json(empty))
        codes, blocks = [], []
        for code, block in evidence:
            cost = len(_json(block)) + int(bool(blocks))
            if cost <= remaining // 2:
                blocks.append(block)
                codes.append(code)
                remaining -= cost
        if remaining >= 0:
            projected = _fit_json(scene_slice, remaining + 2)
            dynamic = _json({"scene_slice": projected or {}, "rag_hits": blocks})
        else:
            dynamic = "{}" if budget >= 2 else ""
    messages = [system, {"role": "user", "content": _json(anchor)}, {"role": "user", "content": dynamic}]
    baseline = raw_baseline_payload if raw_baseline_payload is not None else {**anchor, **original}
    raw_bytes = len(_json([system, {"role": "user", "content": _json(baseline)}]).encode())
    compiled_bytes = len(_json(messages).encode())
    return {"messages": messages, "context_metrics": {
        "static_prefix_sha256": hashlib.sha256(prefix.encode()).hexdigest(),
        "raw_bytes": raw_bytes, "compiled_bytes": compiled_bytes,
        "compression_ratio": 1 - compiled_bytes / raw_bytes, "truncated": truncated,
        "rag_chunk_codes": codes, "active_preference_keys": [_get(p, "preference_key") for p in prefs],
        "active_issue_codes": [_get(i, "issue_code") for i in issues],
    }}


class ContextCompiler:
    """供编排器使用的无状态入口，也可单独调用投影和组装函数。"""

    build_entity_registry = staticmethod(build_entity_registry)
    project_scene_slice = staticmethod(project_scene_slice)
    compile_messages = staticmethod(compile_messages)
