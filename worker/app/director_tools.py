"""编导工具白名单。每次调用由运行器提供可信的剧目、召回结果和数据库事务。"""

import json
from dataclasses import asdict
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlalchemy import select

from app.context_compiler import project_scene_slice
from app.guardrail_engine import GuardrailEngine
from app.json_patch import compute_version_hash, resolve_json_path
from app.models import (
    AgentPatchProposal,
    AgentRun,
    MusicalFusionPlan,
    MusicalScript,
    RehearsalIssueLedger,
    RoleTrainingPlan,
    SongAdaptation,
)
from app.rag.retriever import HybridRetriever


TARGETS = {
    "musical_script": MusicalScript,
    "song_adaptation": SongAdaptation,
    "musical_fusion_plan": MusicalFusionPlan,
    "role_training_plan": RoleTrainingPlan,
}
TargetType = Literal["musical_script", "song_adaptation", "musical_fusion_plan", "role_training_plan"]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Search(Arguments):
    query: str = Field(min_length=1, max_length=240)
    age_band: Literal["6-8", "8-10", "10-12", "all"] | None = None
    top_k: int = Field(4, ge=1, le=15)


class ScriptSlice(Arguments):
    script_id: UUID
    act_index: int | None = Field(None, ge=0)
    related_scene: str = ""
    target_roles: list[str] | None = None


class FusionSlice(Arguments):
    fusion_plan_id: UUID
    related_scene: str = ""
    target_roles: list[str] | None = None


class TrainingSlice(Arguments):
    role_training_plan_id: UUID
    target_roles: list[str] | None = None


class Project(Arguments):
    project_id: UUID


class StageCheck(Arguments):
    candidate_type: Literal[
        "musical_script", "song_adaptation", "musical_fusion_plan", "role_training_plan", "rehearsal_review"
    ]
    candidate_payload: dict
    entity_registry: dict
    retrieved_chunks: list[dict] | None = None


class Citation(Arguments):
    chunk_code: str
    excerpt: str | None = None


class PatchArgs(Arguments):
    run_id: UUID
    project_id: UUID
    target_type: TargetType
    target_id: UUID
    json_path: str = Field(min_length=1, max_length=200)
    operation: Literal["replace", "append"]
    after_value: JsonValue
    rationale: str = Field(min_length=1, max_length=2400)
    citations: list[str | Citation]
    risk_level: Literal["low", "medium", "high"] = "medium"
    idempotency_key: str = Field("", max_length=128)


class ToolRegistry:
    # 只在这里登记的工具可见或可执行。阶段执行器还会进一步缩小可调用集合。
    tools = {
        "search_hakka_corpus": (Search, "检索客家文化资料及通用条目"),
        "query_age_safety_rules": (Search, "检索分龄舞台安全规则及通用条目"),
        "get_script_scene_slice": (ScriptSlice, "读取指定幕次或角色的剧本切片"),
        "get_fusion_segment_slice": (FusionSlice, "读取相关歌舞融合段落"),
        "get_role_training_slice": (TrainingSlice, "读取指定角色的训练项"),
        "get_rehearsal_issue_ledger": (Project, "读取本剧目跨轮次排练问题"),
        "verify_stage_constraints": (StageCheck, "核验角色、时长、场地、引用和视频边界"),
        "propose_artifact_patch": (PatchArgs, "暂存单处修改，等待教师审批"),
    }

    def __init__(self, db, run_id, project_id, settings, entity_registry=None, retrieved_chunks=()):
        self.db, self.run_id, self.project_id = db, run_id, project_id
        self.registry = entity_registry or {}
        self.chunks = {row["chunk_code"]: row for row in retrieved_chunks}
        self.settings = settings
        self.calls = []

    @classmethod
    def schemas(cls):
        return [
            {
                "type": "function",
                "function": {"name": name, "description": desc, "parameters": args.model_json_schema()},
            }
            for name, (args, desc) in sorted(cls.tools.items())
        ]

    def call(self, name, arguments):
        if name not in self.tools:
            raise ValueError(f"未登记的编导工具：{name}")

        def json_default(value):
            if isinstance(value, UUID):
                return str(value)
            raise TypeError("工具参数必须为 JSON 值或 UUID")

        args = self.tools[name][0].model_validate_json(
            json.dumps(arguments, ensure_ascii=False, default=json_default), strict=True
        )
        result = getattr(self, name)(**args.model_dump())
        self.calls.append({"tool": name, "arguments": args.model_dump(mode="json"), "ok": True})
        return result

    def _record(self, model, record_id):
        row = self.db.get(model, record_id)
        if row is None or row.project_id != self.project_id:
            raise ValueError("目标产物不存在或不属于本次剧目")
        return row

    def _search(self, corpus, query, age_band, top_k):
        hits = [
            asdict(hit)
            for hit in HybridRetriever(self.db, self.settings).search(
                query, corpus, age_band, top_k, include_general=True
            )
        ]
        self.chunks.update({hit["chunk_code"]: hit for hit in hits})
        return hits

    def search_hakka_corpus(self, query, age_band=None, top_k=4):
        return self._search("hakka_culture", query, age_band, top_k)

    def query_age_safety_rules(self, query, age_band=None, top_k=4):
        return self._search("child_stage_safety", query, age_band, top_k)

    def get_script_scene_slice(self, script_id, **filters):
        row = self._record(MusicalScript, script_id)
        return project_scene_slice(row.edited_content or row.content, **filters)

    def get_fusion_segment_slice(self, fusion_plan_id, **filters):
        row = self._record(MusicalFusionPlan, fusion_plan_id)
        script = self._record(MusicalScript, row.script_id)
        return project_scene_slice(
            script.edited_content or script.content, fusion_content=row.edited_content or row.content, **filters
        )["fusion_segments"]

    def get_role_training_slice(self, role_training_plan_id, target_roles=None):
        row = self._record(RoleTrainingPlan, role_training_plan_id)
        return project_scene_slice(
            {}, role_training_content=row.edited_content or row.content, target_roles=target_roles
        )["role_tasks"]

    def get_rehearsal_issue_ledger(self, project_id):
        if project_id != self.project_id:
            raise ValueError("不能读取其他剧目的账本")
        rows = self.db.scalars(
            select(RehearsalIssueLedger)
            .where(RehearsalIssueLedger.project_id == project_id)
            .order_by(RehearsalIssueLedger.issue_code)
        )
        return [
            {
                key: getattr(row, key)
                for key in ("issue_code", "status", "category", "summary", "target_role_or_scene")
            }
            for row in rows
        ]

    def verify_stage_constraints(self, candidate_type, candidate_payload, entity_registry, retrieved_chunks=None):
        if self.registry and entity_registry != self.registry:
            raise ValueError("不得改写冻结的剧目契约")
        if retrieved_chunks is not None and any(
            c != self.chunks.get(c.get("chunk_code")) for c in retrieved_chunks
        ):
            raise ValueError("只允许使用本轮真实召回的依据")
        return (
            GuardrailEngine()
            .verify(candidate_type, candidate_payload, self.registry or entity_registry, list(self.chunks.values()))
            .dump()
        )

    @staticmethod
    def _receipt(row):
        return {
            "proposal_id": str(row.id),
            "status": row.status,
            "idempotency_key": row.idempotency_key,
            "target_type": row.target_type,
            "target_id": str(row.target_id),
            "json_path": row.json_path,
            "operation": row.operation,
            "before_value": row.before_value,
            "after_value": row.after_value,
            "base_version_hash": row.base_version_hash,
        }

    def propose_artifact_patch(self, **arguments):
        args = PatchArgs.model_validate(arguments)
        if (args.run_id, args.project_id) != (self.run_id, self.project_id):
            raise ValueError("提案必须属于当前运行与剧目")
        run = self.db.get(AgentRun, self.run_id, with_for_update=True)
        if run is None or run.project_id != self.project_id:
            raise ValueError("运行记录与剧目不匹配")
        data = args.model_dump(mode="json")
        identity = {
            k: data[k]
            for k in ("run_id", "project_id", "target_type", "target_id", "json_path", "operation", "after_value")
        }
        key = args.idempotency_key or compute_version_hash(identity)
        prior = self.db.scalar(select(AgentPatchProposal).where(AgentPatchProposal.idempotency_key == key))
        if prior is not None:
            if prior.run_id != self.run_id or prior.project_id != self.project_id:
                raise ValueError("幂等键已用于另一运行")
            return self._receipt(prior)
        target = self._record(TARGETS[args.target_type], args.target_id)
        current = target.edited_content or target.content
        report = GuardrailEngine().patch(
            args.target_type, current, data, self.registry or run.entity_registry, list(self.chunks.values())
        )
        if not report.passed:
            raise ValueError(f"补丁未通过核验：{report.dump()}")
        row = AgentPatchProposal(
            run_id=self.run_id,
            project_id=self.project_id,
            target_type=args.target_type,
            target_id=args.target_id,
            target_title=target.title,
            json_path=args.json_path,
            operation=args.operation,
            before_value=resolve_json_path(current, args.json_path),
            after_value=args.after_value,
            base_version_hash=compute_version_hash(current),
            idempotency_key=key,
            rationale=args.rationale,
            citations=data["citations"],
            risk_level=args.risk_level,
            status="PENDING",
        )
        self.db.add(row)
        self.db.flush()
        return self._receipt(row)
