from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue

from app.schemas.base import ApiSchema


Mode = Literal["project_bootstrap", "rehearsal_diagnose_patch"]
RunStatus = Literal["PLANNING", "EXECUTING", "VERIFYING", "AWAITING_APPROVAL", "SUCCEEDED", "FAILED"]


class BootstrapGoal(ApiSchema):
    theme: str = Field(min_length=1, max_length=200, description="剧目主题")
    duration_minutes: int = Field(10, ge=3, le=60, description="剧目总时长（分钟）")
    actor_count: int = Field(12, ge=1, le=120, description="总演员数")
    age_group: str = Field("8-10岁", min_length=1, max_length=80, description="演员年龄段")
    stage_space: str = Field("普通教室", min_length=1, max_length=1200, description="排练场地")
    style_requirements: str = Field("适合少儿排演", max_length=1200, description="剧目风格")
    required_elements: str = Field("", max_length=1200, description="必须出现的元素")
    forbidden_content: str = Field("", max_length=1200, description="禁忌内容")
    source_song: str = Field("客家山歌", min_length=1, max_length=200, description="唱段参考曲目")
    rehearsal_days: int = Field(3, ge=1, le=90, description="排练天数")
    session_minutes: int = Field(40, ge=5, le=180, description="每次训练时长")
    training_focus: str = Field("唱跳配合与走位", min_length=1, max_length=1200, description="训练重点")


class DiagnoseGoal(ApiSchema):
    observation_notes: str = Field(min_length=1, max_length=4000, description="教师现场观察，作为复盘事实来源")
    script_id: UUID | None = Field(None, description="指定剧本，缺省使用本剧目最近有正文的剧本")
    event_date: date = Field(default_factory=date.today, description="排练日期")
    rehearsal_content: str = Field("剧目合排", max_length=1200, description="本轮排练内容")
    related_scene: str = Field("", max_length=240, description="需要诊断的幕次")
    strengths: str = Field("", max_length=1200, description="现场观察到的亮点")
    next_goal: str = Field("复核问题段落", max_length=1200, description="下轮排练目标")


class BootstrapRequest(ApiSchema):
    mode: Literal["project_bootstrap"]
    goal_input: BootstrapGoal


class DiagnoseRequest(ApiSchema):
    mode: Literal["rehearsal_diagnose_patch"]
    project_id: UUID = Field(description="诊断已有剧目的编号")
    goal_input: DiagnoseGoal


RunRequest = Annotated[BootstrapRequest | DiagnoseRequest, Field(discriminator="mode")]


class RunInfo(ApiSchema):
    id: UUID
    task_id: UUID
    project_id: UUID | None
    trace_id: str = Field(description="跨服务链路编号")
    mode: Mode
    status: RunStatus
    goal_input: dict
    plan_dag: dict
    entity_registry: dict
    guardrail_summary: dict
    usage_summary: dict
    error_message: str | None
    created_by: str
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class LedgerInfo(ApiSchema):
    step_index: int
    step_key: str
    step_type: str
    status: str
    model_tier: str
    provider: str
    model: str
    input_digest: str
    context_metrics: dict
    tool_interactions: list
    output_snapshot: dict
    guardrail_report: dict
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    latency_ms: int


class ProposalInfo(ApiSchema):
    id: UUID
    run_id: UUID
    project_id: UUID
    idempotency_key: str
    target_type: str
    target_id: UUID
    target_title: str
    json_path: str
    operation: str
    base_version_hash: str
    before_value: JsonValue
    after_value: JsonValue
    rationale: str
    citations: list
    risk_level: str
    status: str
    decided_by: str
    decided_at: datetime | None
    decision_reason: str
    created_at: datetime


class RunDetail(RunInfo):
    steps: list[LedgerInfo] = Field(description="按执行顺序排列的步骤账本")
    proposals: list[ProposalInfo] = Field(description="由本次运行产生的暂存差异与审批状态")


class RejectRequest(ApiSchema):
    reason: str = Field("", max_length=1200, description="可选的驳回原因")
