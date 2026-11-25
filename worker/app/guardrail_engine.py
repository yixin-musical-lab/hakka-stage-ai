"""对候选产物和暂存提案执行可定位、可重放的确定性检查。"""

import re
from dataclasses import asdict, dataclass

from pydantic import ValidationError

from app.json_patch import PatchPathError, apply_json_patch, validate_patch_schema
from app.rag.citations import verify_citations
from app.schemas import (
    MusicalFusionContent,
    MusicalScriptContent,
    RehearsalReviewContent,
    RoleTrainingContent,
    SongAdaptationContent,
)


SCHEMAS = {
    "musical_script": MusicalScriptContent,
    "song_adaptation": SongAdaptationContent,
    "musical_fusion_plan": MusicalFusionContent,
    "role_training_plan": RoleTrainingContent,
    "rehearsal_review": RehearsalReviewContent,
}
GROUPS = {"全体", "全员", "群演", "群演组", "旁白", "领舞", "主角组", "配角组", "合唱组"}
NOTES = {
    "musical_script": "director_notes",
    "song_adaptation": "review_notes",
    "musical_fusion_plan": "rehearsal_notes",
    "role_training_plan": "teacher_checkpoints",
    "rehearsal_review": "reviewer_notes",
}
RISK = re.compile(r"空中托举|托举|连续后手翻|硬地跪跳|闭灯奔跑交叉|连续翻滚|强迫下腰|下腰")
VIDEO = re.compile(
    r"(?:从|根据)?视频(?:画面|中)?(?:可以|可|能)?(?:看到|看出|可见|显示|发现)|(?:通过|根据)(?:对)?(?:排练)?视频分析(?:得出|判断|确认|发现)|分析视频(?:画面)?(?:得出|发现|可见)|视频(?:的)?第?\s*[\d零一二三四五六七八九十百.]+\s*秒[^，。；]{0,24}(?:动作|姿势|不标准|错误)"
)
# 顿号属于同一动作清单；标点、转折和后续指令会开启新的判断范围。
CLAUSE_BREAK = re.compile(r"[，,。.;；!?！？\n]|但|却|改为|转而|然后|随后|接着|接下来|(?:并|而|仍然?)(?:安排|执行|进行|要求)")
# 只消去被明确驳回的引号内原建议；引号外的下一项安排照常检查。
REJECTED_QUOTE = re.compile(r"(?:原)?建议(?:‘[^’\n]*’|“[^”\n]*”)(?:已|已被)驳回")
NEGATION = re.compile(
    # “防止安排托举”直接否定该动作；“为防止碰撞安排托举”中，后面的安排是新的肯定指令。
    r"(?:(?:规避|防范|防止|远离|严防)(?!.{1,40}(?:安排|执行|采用|要求))|"
    r"禁止|不得|避免|切勿|严禁|禁用|杜绝|取消|不要|不能|不应|不做|未|没有|不可|不安排|"
    r"排除|驳回|否决|摒弃|非(?=$)|(?:替代|替换)(?!为|成|方案|演员)|删去|免去|绝不依赖|"
    r"无(?:任何(?:形式的)?)?(?=$|[‘“「]|站立|跳跃|旋转|跪跳|翻滚|托举|下腰|空中|硬地|连续|强迫|高危动作))"
    r".{0,40}\Z"
)
# 视频事实声明只认针对“看见/分析”的否定，安全动作的“替代、无”等词不能豁免视觉断言。
VIDEO_NEGATION = re.compile(r"(?:禁止|不得|避免|切勿|严禁|取消|不要|不能|不应|不做|未|没有|不可|不安排).{0,14}\Z")
AI_VIDEO_NOTICE = re.compile(
    r"AI\s*(?:未|没有|不)\s*(?:(?:对)?(?:任何)?视频(?:内容|画面)?(?:进行)?分析|分析(?:过)?(?:任何)?视频)", re.I
)


@dataclass
class GuardrailViolation:
    code: str
    guard_name: str
    json_path: str
    expected: object
    actual: object
    fix_hint: str


@dataclass
class GuardrailReport:
    passed: bool
    violations: list[GuardrailViolation]

    def dump(self):
        return asdict(self)


def _path(parts):
    result = ""
    for token in parts:
        result += f"[{token}]" if isinstance(token, int) else ("." if result else "") + str(token)
    return result


def _strings(value, parts=()):
    if isinstance(value, str):
        yield _path(parts), value
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from _strings(child, (*parts, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _strings(child, (*parts, index))


def _schema_errors(kind, payload, guard):
    try:
        SCHEMAS[kind].model_validate(payload, strict=True)
    except ValidationError as exc:
        return [
            GuardrailViolation(
                "INVALID_SCHEMA",
                guard,
                _path(e["loc"]),
                e["msg"],
                str(e.get("input"))[:180],
                "按正式业务字段类型和取值范围修复此处",
            )
            for e in exc.errors(include_url=False)
        ]
    if not payload["title"].strip() or len(payload["title"]) > 200:
        return [
            GuardrailViolation(
                "INVALID_TITLE", guard, "title", "1～200 字标题", payload["title"][:210], "使用可保存的简短标题"
            )
        ]
    return []


class GuardrailEngine:
    def verify(
        self, candidate_type, candidate_payload, entity_registry, retrieved_chunks=(), *, require_citation=True
    ):
        doc, registry = candidate_payload, entity_registry
        violations = _schema_errors(candidate_type, doc, "ContentSchema")
        if violations:
            return GuardrailReport(False, violations)

        def add(code, guard, path, expected, actual, hint):
            violations.append(GuardrailViolation(code, guard, path, expected, actual, hint))

        names = {r["name"] for r in registry.get("characters", [])} | GROUPS
        if candidate_type == "musical_script":
            acts = doc["acts"]
            total = sum(a["duration_minutes"] for a in acts)
            target = registry["duration_minutes"]
            if not acts or abs(total - target) > 1:
                if not acts:
                    add("DURATION", "DurationConservationGuard", "acts", target, [], "至少编排一幕")
                else:
                    # 优先修改最长幕；超额大于单幕时继续分摊，局部指令不会产生负时长。
                    delta = target - total
                    for i in sorted(range(len(acts)), key=lambda i: -acts[i]["duration_minutes"]):
                        old = acts[i]["duration_minutes"]
                        change = max(-old, delta)
                        if change:
                            add(
                                "DURATION",
                                "DurationConservationGuard",
                                f"acts[{i}].duration_minutes",
                                old + change,
                                old,
                                f"当前共 {total} 分钟，目标 {target} 分钟，调整本幕配额",
                            )
                        delta -= change
                        if not delta:
                            break
        role_fields = {"role_name", "suggested_roles", "singing_roles"}
        young = bool(
            re.search(
                r"低龄|低年级|(?<![0-9])(?:[6-9]|[六七八九])\s*(?:[-~～至到–—]|岁)",
                str(registry.get("age_group", "")),
            )
        )
        spaces = f"{registry.get('stage_space', '')} {doc.get('stage_space', '')}"
        small = bool(re.search(r"教室|小场地|小舞台|6\s*m?\s*[x×*]\s*8", spaces, re.I))
        if "actor_count" in doc and doc["actor_count"] != registry.get("actor_count"):
            add(
                "CAPACITY",
                "StageCapacityAndSafetyGuard",
                "actor_count",
                registry.get("actor_count"),
                doc["actor_count"],
                "采用已登记的演员总数",
            )
        for path, value in _strings(doc):
            field = path.rsplit(".", 1)[-1].split("[")[0]
            if field in role_fields and candidate_type != "rehearsal_review" and value not in names:
                add(
                    "CHARACTER", "CharacterSetGuard", path, sorted(names), value, "使用剧目登记角色或允许的集体角色"
                )
            if field in {"formation_suggestion", "stage_direction", "dance_form", "suggestion", "blocking_tips"}:
                numbers = [int(n) for n in re.findall(r"(\d+)\s*(?:名演员|名学生|人)", value)]
                for groups, each in re.findall(
                    r"(\d+)\s*(?:排|组|列)[，,\s]*(?:每排|每组|每列)\s*(\d+)\s*人", value
                ):
                    numbers.append(int(groups) * int(each))
                capacity = registry.get("actor_count")
                if capacity is not None and any(n > capacity for n in numbers):
                    add(
                        "FORMATION_SIZE",
                        "StageCapacityAndSafetyGuard",
                        path,
                        capacity,
                        value,
                        "调整队形人数，不超过实际演员数",
                    )
            if young or small:
                action_text = REJECTED_QUOTE.sub("。", value)
                for match in RISK.finditer(action_text):
                    clause = CLAUSE_BREAK.split(action_text[: match.start()])[-1]
                    if not NEGATION.search(clause):
                        add(
                            "UNSAFE_ACTION",
                            "StageCapacityAndSafetyGuard",
                            path,
                            "地面低负荷动作",
                            value,
                            "替换为原地踏步、伸臂或亮灯步行",
                        )
                        break
            if candidate_type == "rehearsal_review" and any(
                not VIDEO_NEGATION.search(CLAUSE_BREAK.split(value[: m.start()])[-1]) for m in VIDEO.finditer(value)
            ):
                add("VIDEO_CLAIM", "VideoBoundaryGuard", path, "只引用人工观察", value, "删除未经观察的画面判断")
        if candidate_type == "rehearsal_review":
            note = doc["boundary_note"]
            if not (
                re.search(r"视频.{0,12}(?:仅供|只供|仅用于|只用于)人工(?:查看|回看|观看)", note)
                and AI_VIDEO_NOTICE.search(note)
            ):
                add(
                    "VIDEO_NOTICE",
                    "VideoBoundaryGuard",
                    "boundary_note",
                    "视频仅供人工查看，AI 未分析视频",
                    note,
                    "写明人工查看与 AI 分析边界",
                )
        if require_citation or retrieved_chunks:
            violations.extend(self.citations(doc, retrieved_chunks, NOTES[candidate_type], require_citation))
        return GuardrailReport(not violations, violations)

    @staticmethod
    def citations(payload, chunks, path="citations", required=True):
        report = verify_citations(payload, chunks)
        if report["valid"] and (not chunks or not required or report["checked_count"]):
            return []
        allowed = [c["chunk_code"] if isinstance(c, dict) else c.chunk_code for c in chunks]
        # 返回实际包含伪码的字段；缺引用时指定业务备注，修复无需重写整篇。
        bad = report["invalid_codes"]
        paths = {p for p, v in _strings(payload) if any(code and code in v for code in bad)}
        return [
            GuardrailViolation(
                "CITATION", "CitationGroundingGuard", p, allowed, bad, "仅引用本次召回的编号，摘录须与分块原文相符"
            )
            for p in sorted(paths or {path})
        ]

    def patch(self, target_type, content, proposal, registry, chunks):
        try:
            patched = apply_json_patch(
                content, proposal["json_path"], proposal["operation"], proposal["after_value"]
            )
            validate_patch_schema(SCHEMAS[target_type], patched, proposal["json_path"], proposal["operation"])
        except ValidationError:
            return GuardrailReport(False, _schema_errors(target_type, patched, "PatchPathValidGuard"))
        except PatchPathError as exc:
            return GuardrailReport(
                False,
                [
                    GuardrailViolation(
                        "PATCH_PATH",
                        "PatchPathValidGuard",
                        "json_path",
                        "现有路径及匹配的类型",
                        proposal["json_path"],
                        str(exc),
                    )
                ],
            )
        # 旧稿内的历史引用不作为本次新增引用；本次提案正文与依据单独逐条核验。
        violations = self.verify(target_type, patched, registry, (), require_citation=False).violations
        violations.extend(self.citations(proposal, chunks))
        if chunks and not proposal.get("citations") and not any(v.code == "CITATION" for v in violations):
            violations.extend(self.citations({"citations": []}, chunks))
        return GuardrailReport(not violations, violations)
