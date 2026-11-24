import uuid
from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


# PostgreSQL 使用 JSONB；SQLite 单测使用原生 JSON 编解码，两端持久化同一种结构。
JSON_DOCUMENT = JSON().with_variant(JSONB(), "postgresql")


class AgentRun(Base):
    """一次智能体运行，保留目标、计划、检查结果及全程用量。"""

    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint("mode IN ('project_bootstrap', 'rehearsal_diagnose_patch')", name="ck_agent_runs_mode"),
        CheckConstraint(
            "status IN ('PLANNING', 'EXECUTING', 'VERIFYING', 'AWAITING_APPROVAL', 'SUCCEEDED', 'FAILED')",
            name="ck_agent_runs_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ai_tasks.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    trace_id: Mapped[str] = mapped_column(String(64), index=True)
    mode: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(40), default="PLANNING")
    goal_input: Mapped[dict] = mapped_column(JSON_DOCUMENT, default=dict)
    plan_dag: Mapped[dict] = mapped_column(JSON_DOCUMENT, default=dict)
    entity_registry: Mapped[dict] = mapped_column(JSON_DOCUMENT, default=dict)
    guardrail_summary: Mapped[dict] = mapped_column(JSON_DOCUMENT, default=dict)
    usage_summary: Mapped[dict] = mapped_column(JSON_DOCUMENT, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class AgentStepLedger(Base):
    """同一运行的每个步骤只有一个检查点，完成后以输出快照回放。"""

    __tablename__ = "agent_step_ledgers"
    __table_args__ = (
        UniqueConstraint("run_id", "step_key", name="uq_agent_step_ledgers_run_step"),
        CheckConstraint(
            "step_type IN ('PLAN', 'TOOL_READ', 'LLM_GENERATE', 'GUARDRAIL_CHECK', 'CRITIQUE_REPAIR', 'PATCH_PROPOSE')",
            name="ck_agent_step_ledgers_type",
        ),
        CheckConstraint("model_tier IN ('lite', 'pro', 'deterministic')", name="ck_agent_step_ledgers_tier"),
        CheckConstraint("status IN ('RUNNING', 'COMPLETED', 'FAILED')", name="ck_agent_step_ledgers_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True)
    step_index: Mapped[int] = mapped_column(Integer)
    step_key: Mapped[str] = mapped_column(String(80))
    step_type: Mapped[str] = mapped_column(String(40))
    model_tier: Mapped[str] = mapped_column(String(20), default="deterministic")
    provider: Mapped[str] = mapped_column(String(40), default="")
    model: Mapped[str] = mapped_column(String(80), default="")
    input_digest: Mapped[str] = mapped_column(String(64), default="")
    context_metrics: Mapped[dict] = mapped_column(JSON_DOCUMENT, default=dict)
    tool_interactions: Mapped[list] = mapped_column(JSON_DOCUMENT, default=list)
    output_snapshot: Mapped[dict] = mapped_column(JSON_DOCUMENT, default=dict)
    guardrail_report: Mapped[dict] = mapped_column(JSON_DOCUMENT, default=dict)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(30), default="RUNNING")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ArtifactEditMetric(Base):
    """每份产物只统计最近确认稿，使自动保存和重复提交不会放大样本权重。"""

    __tablename__ = "artifact_edit_metrics"
    __table_args__ = (UniqueConstraint("artifact_type", "artifact_id", name="uq_artifact_edit_metrics_artifact"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    artifact_type: Mapped[str] = mapped_column(String(40))
    artifact_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    trace_id: Mapped[str] = mapped_column(String(64), index=True, default="")
    prompt_version: Mapped[str] = mapped_column(String(60), default="")
    overall_retention_rate: Mapped[float] = mapped_column(Float)
    modified_fields: Mapped[list] = mapped_column(JSON_DOCUMENT, default=list)
    char_diff_count: Mapped[int] = mapped_column(Integer)
    editor_identifier: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
