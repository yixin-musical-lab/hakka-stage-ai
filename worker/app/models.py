import uuid
from typing import Any
from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, CheckConstraint, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.trace import get_trace_id


# PostgreSQL 使用 JSONB；SQLite 单测使用原生 JSON 编解码，两端持久化同一种结构。
JSON_DOCUMENT = JSON().with_variant(JSONB(), "postgresql")


def _uuid() -> uuid.UUID:
    """生成 PostgreSQL UUID 主键。"""

    return uuid.uuid4()


def _now() -> datetime:
    """生成 UTC-naive 时间。"""

    return datetime.utcnow()


class Course(Base):
    """课程基础信息。"""

    __tablename__ = "courses"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(200))
    dance_style: Mapped[str] = mapped_column(String(120))
    theme: Mapped[str] = mapped_column(String(200))
    age_group: Mapped[str] = mapped_column(String(80))
    duration_minutes: Mapped[int] = mapped_column(Integer)
    student_count: Mapped[int] = mapped_column(Integer)
    learning_level: Mapped[str] = mapped_column(String(120))
    course_style: Mapped[str] = mapped_column(String(120))
    teaching_goal: Mapped[str] = mapped_column(Text)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80), default="demo-teacher")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class LessonPlan(Base):
    """教案生成结果。"""

    __tablename__ = "lesson_plans"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    course_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("courses.id"))
    title: Mapped[str] = mapped_column(String(200), default="待生成教案")
    status: Mapped[str] = mapped_column(String(40), default="draft")
    content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    edited_content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    raw_model_info: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class LessonPlanVariant(Base):
    """T02 教案变体关系表的 Worker 侧镜像。

    Worker 主要通过任务快照生成正文，但仍注册此模型，保证 Worker 单独启动时
    ``create_all`` 能看到完整的新表结构。
    """

    __tablename__ = "lesson_plan_variants"

    lesson_plan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("lesson_plans.id", ondelete="CASCADE"),
        primary_key=True,
    )
    source_lesson_plan_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("lesson_plans.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    variant_type: Mapped[str] = mapped_column(String(40))
    adjustment_direction: Mapped[str] = mapped_column(Text, default="")
    source_title_snapshot: Mapped[str] = mapped_column(String(200))
    source_content_snapshot: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class MusicalProject(Base):
    """歌舞剧项目基础信息。"""

    __tablename__ = "musical_projects"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(200))
    theme: Mapped[str] = mapped_column(String(200))
    duration_minutes: Mapped[int] = mapped_column(Integer)
    actor_count: Mapped[int] = mapped_column(Integer)
    age_group: Mapped[str] = mapped_column(String(80))
    style_requirements: Mapped[str] = mapped_column(Text)
    required_elements: Mapped[str] = mapped_column(Text, default="")
    forbidden_content: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(80), default="demo-teacher")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class MusicalScript(Base):
    """M01 剧本与剧情结构生成结果。"""

    __tablename__ = "musical_scripts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("musical_projects.id"))
    title: Mapped[str] = mapped_column(String(200), default="待生成剧本")
    status: Mapped[str] = mapped_column(String(40), default="draft")
    content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    edited_content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    raw_model_info: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class SongAdaptation(Base):
    """M03 唱段适配与歌词改写建议。"""

    __tablename__ = "song_adaptations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("musical_projects.id"))
    script_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("musical_scripts.id"))
    title: Mapped[str] = mapped_column(String(200), default="待生成唱段适配建议")
    status: Mapped[str] = mapped_column(String(40), default="draft")
    source_song: Mapped[str] = mapped_column(String(200), default="")
    related_scene: Mapped[str] = mapped_column(String(240), default="")
    lyrics_text: Mapped[str] = mapped_column(Text)
    music_structure: Mapped[str] = mapped_column(Text)
    adaptation_goal: Mapped[str] = mapped_column(Text)
    singing_roles: Mapped[str] = mapped_column(Text, default="")
    rewrite_intensity: Mapped[str] = mapped_column(String(80), default="light_rewrite")
    content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    edited_content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    raw_model_info: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class MusicalFusionPlan(Base):
    """M04 歌舞融合结构设计结果，字段必须与 Backend ORM 保持一致。"""

    __tablename__ = "musical_fusion_plans"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("musical_projects.id"))
    script_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("musical_scripts.id"))
    song_adaptation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("song_adaptations.id", ondelete="SET NULL"),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(String(200), default="待生成歌舞融合建议")
    status: Mapped[str] = mapped_column(String(40), default="draft")
    source_mode: Mapped[str] = mapped_column(String(40), default="manual")
    music_title: Mapped[str] = mapped_column(String(200), default="")
    related_scene: Mapped[str] = mapped_column(String(240))
    manual_music_structure: Mapped[str] = mapped_column(Text, default="")
    manual_lyrics_summary: Mapped[str] = mapped_column(Text, default="")
    actor_count: Mapped[int] = mapped_column(Integer)
    stage_space: Mapped[str] = mapped_column(Text)
    fusion_goal: Mapped[str] = mapped_column(Text)
    additional_constraints: Mapped[str] = mapped_column(Text, default="")
    content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    edited_content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    raw_model_info: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class RoleTrainingPlan(Base):
    """M05 分角色训练计划生成结果。"""

    __tablename__ = "role_training_plans"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("musical_projects.id"))
    script_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("musical_scripts.id"))
    title: Mapped[str] = mapped_column(String(200), default="待生成分角色训练计划")
    status: Mapped[str] = mapped_column(String(40), default="draft")
    rehearsal_days: Mapped[int] = mapped_column(Integer)
    session_minutes: Mapped[int] = mapped_column(Integer)
    training_focus: Mapped[str] = mapped_column(Text)
    notes: Mapped[str] = mapped_column(Text, default="")
    content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    edited_content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    raw_model_info: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class RehearsalReview(Base):
    """M08 排练 / 演出复盘报告，字段必须与 Backend ORM 保持一致。"""

    __tablename__ = "rehearsal_reviews"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("musical_projects.id"))
    script_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("musical_scripts.id"))
    fusion_plan_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("musical_fusion_plans.id", ondelete="SET NULL"), nullable=True
    )
    role_training_plan_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("role_training_plans.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(200), default="待生成排练复盘报告")
    status: Mapped[str] = mapped_column(String(40), default="draft")
    event_type: Mapped[str] = mapped_column(String(40), default="rehearsal")
    event_date: Mapped[date] = mapped_column(Date)
    rehearsal_content: Mapped[str] = mapped_column(Text)
    observation_notes: Mapped[str] = mapped_column(Text)
    strengths: Mapped[str] = mapped_column(Text, default="")
    issues: Mapped[str] = mapped_column(Text, default="")
    review_focus: Mapped[list] = mapped_column(JSONB, default=list)
    next_goal: Mapped[str] = mapped_column(Text)
    video_object_key: Mapped[str] = mapped_column(String(500), default="")
    video_original_file_name: Mapped[str] = mapped_column(String(240), default="")
    video_content_type: Mapped[str] = mapped_column(String(120), default="")
    video_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    video_notes: Mapped[str] = mapped_column(Text, default="")
    content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    edited_content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    raw_model_info: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class ClassInteraction(Base):
    """T05 老师可现场执行的课堂互动方案。"""

    __tablename__ = "class_interactions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    source_lesson_plan_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    title: Mapped[str] = mapped_column(String(200), default="待生成课堂互动方案")
    status: Mapped[str] = mapped_column(String(40), default="draft")
    course_theme: Mapped[str] = mapped_column(String(200))
    age_group: Mapped[str] = mapped_column(String(80))
    teaching_phase: Mapped[str] = mapped_column(String(40))
    interaction_goal: Mapped[str] = mapped_column(Text)
    class_style: Mapped[str] = mapped_column(String(120))
    duration_minutes: Mapped[int] = mapped_column(Integer)
    student_count: Mapped[int] = mapped_column(Integer)
    space_materials: Mapped[str] = mapped_column(Text, default="")
    lesson_context: Mapped[str] = mapped_column(Text, default="")
    lesson_context_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    edited_content: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    raw_model_info: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class AiTask(Base):
    """AI 异步任务状态。"""

    __tablename__ = "ai_tasks"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    # 旧任务经迁移后使用空链路号和第零代租约，新任务在写入时绑定当前链路。
    trace_id: Mapped[str] = mapped_column(String(64), index=True, default=get_trace_id, server_default="")
    lease_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    checkpoint_step: Mapped[str] = mapped_column(String(80), default="", server_default="")
    task_type: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(40), default="PENDING")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    business_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    input_snapshot: Mapped[dict] = mapped_column(JSONB)
    result_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[str] = mapped_column(String(80), default="demo-teacher")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class WorkflowTemplate(Base):
    """Worker 侧 RunningHub 工作流模板镜像。"""

    __tablename__ = "workflow_templates"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    provider: Mapped[str] = mapped_column(String(40), default="runninghub")
    external_workflow_id: Mapped[str] = mapped_column(String(120), default="")
    media_type: Mapped[str] = mapped_column(String(40), default="audio")
    status: Mapped[str] = mapped_column(String(40), default="draft")
    owner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class WorkflowTemplateVersion(Base):
    """Worker 侧工作流版本镜像，只读取已发布参数。"""

    __tablename__ = "workflow_template_versions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    template_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("workflow_templates.id", ondelete="CASCADE"), index=True)
    version_number: Mapped[int] = mapped_column(Integer)
    source_filename: Mapped[str] = mapped_column(String(240))
    workflow_hash: Mapped[str] = mapped_column(String(64), index=True)
    workflow_json: Mapped[dict] = mapped_column(JSONB)
    analysis: Mapped[dict] = mapped_column(JSONB, default=dict)
    parameter_config: Mapped[list] = mapped_column(JSONB, default=list)
    output_config: Mapped[list] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(40), default="draft")
    owner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class MediaWorkbenchConfig(Base):
    """Worker 侧工作台配置镜像；运行参数已固化在媒体任务中，Worker 通常只需注册表结构。"""

    __tablename__ = "media_workbench_configs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    provider: Mapped[str] = mapped_column(String(40), index=True)
    capability: Mapped[str] = mapped_column(String(40))
    workflow_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workflow_template_versions.id", ondelete="SET NULL"), nullable=True
    )
    model: Mapped[str] = mapped_column(String(120), default="")
    provider_api_mode: Mapped[str] = mapped_column(String(40), default="")
    default_parameters: Mapped[dict] = mapped_column(JSONB, default=dict)
    input_config: Mapped[dict] = mapped_column(JSONB, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class MediaGeneration(Base):
    """Worker 侧统一媒体任务镜像。"""

    __tablename__ = "media_generations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(200), default="未命名媒体任务")
    workbench_slug: Mapped[str] = mapped_column(String(80), default="", index=True)
    provider: Mapped[str] = mapped_column(String(40), index=True)
    capability: Mapped[str] = mapped_column(String(40), index=True)
    model: Mapped[str] = mapped_column(String(120), default="")
    workflow_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("workflow_template_versions.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="PENDING", index=True)
    prompt: Mapped[str] = mapped_column(Text, default="")
    request_parameters: Mapped[dict] = mapped_column(JSONB, default=dict)
    input_bindings: Mapped[dict] = mapped_column(JSONB, default=dict)
    client_request_id: Mapped[str] = mapped_column(String(100), default="", index=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ProviderTaskRun(Base):
    """Worker 侧供应商运行记录镜像。"""

    __tablename__ = "provider_task_runs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    generation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("media_generations.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(40), index=True)
    external_task_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    provider_status: Mapped[str] = mapped_column(String(80), default="CREATED", index=True)
    request_payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    response_payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    poll_count: Mapped[int] = mapped_column(Integer, default=0)
    next_poll_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class MediaAsset(Base):
    """Worker 侧媒体资产镜像。"""

    __tablename__ = "media_assets"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    generation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("media_generations.id", ondelete="CASCADE"), nullable=True, index=True)
    provider_task_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("provider_task_runs.id", ondelete="SET NULL"), nullable=True)
    role: Mapped[str] = mapped_column(String(40), default="input")
    media_type: Mapped[str] = mapped_column(String(40), default="other")
    storage_mode: Mapped[str] = mapped_column(String(40), default="managed")
    bucket: Mapped[str] = mapped_column(String(120), default="")
    object_key: Mapped[str] = mapped_column(String(600), default="")
    external_url: Mapped[str] = mapped_column(Text, default="")
    original_file_name: Mapped[str] = mapped_column(String(240), default="")
    content_type: Mapped[str] = mapped_column(String(120), default="application/octet-stream")
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider: Mapped[str] = mapped_column(String(40), default="")
    provider_output_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    asset_metadata: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(40), default="AVAILABLE")
    owner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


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


class AgentPatchProposal(Base):
    """工具只能暂存差异；审批时凭整份有效稿的哈希检测并发编辑。"""

    __tablename__ = "agent_patch_proposals"
    __table_args__ = (
        CheckConstraint("target_type IN ('musical_script','song_adaptation','musical_fusion_plan','role_training_plan')",
                        name="ck_agent_patch_target"),
        CheckConstraint("operation IN ('replace','append')", name="ck_agent_patch_operation"),
        CheckConstraint("risk_level IN ('low','medium','high')", name="ck_agent_patch_risk"),
        CheckConstraint("status IN ('PENDING','ACCEPTED','REJECTED','CONFLICT')", name="ck_agent_patch_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("musical_projects.id", ondelete="CASCADE"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    target_type: Mapped[str] = mapped_column(String(40))
    target_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    target_title: Mapped[str] = mapped_column(String(200))
    json_path: Mapped[str] = mapped_column(String(200))
    operation: Mapped[str] = mapped_column(String(20))
    base_version_hash: Mapped[str] = mapped_column(String(64))
    before_value: Mapped[Any] = mapped_column(JSON_DOCUMENT)
    after_value: Mapped[Any] = mapped_column(JSON_DOCUMENT)
    rationale: Mapped[str] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(JSON_DOCUMENT, default=list)
    risk_level: Mapped[str] = mapped_column(String(20), default="medium")
    status: Mapped[str] = mapped_column(String(20), default="PENDING")
    decided_by: Mapped[str] = mapped_column(String(80), default="")
    decision_reason: Mapped[str] = mapped_column(Text, default="")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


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


class TeacherPreferenceMemory(Base):
    """按教师、业务范围和偏好键聚合，样例仅记录简短差异及其产物编号。"""

    __tablename__ = "teacher_preference_memories"
    __table_args__ = (UniqueConstraint("user_identifier", "scope", "preference_key",
                                       name="uq_teacher_pref_user_scope_key"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_identifier: Mapped[str] = mapped_column(String(120), index=True)
    scope: Mapped[str] = mapped_column(String(40))
    preference_key: Mapped[str] = mapped_column(String(80))
    rule_text: Mapped[str] = mapped_column(Text)
    evidence_count: Mapped[int] = mapped_column(Integer, default=0)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    sample_diffs: Mapped[list] = mapped_column(JSON_DOCUMENT, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class RehearsalIssueLedger(Base):
    """同一剧目内的稳定问题编号，时间线依排练轮次保存显现和解决证据。"""

    __tablename__ = "rehearsal_issue_ledgers"
    __table_args__ = (
        UniqueConstraint("project_id", "issue_code", name="uq_rehearsal_issue_project_code"),
        CheckConstraint("status IN ('OPEN','IMPROVING','RESOLVED','REGRESSED')", name="ck_rehearsal_issue_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    issue_code: Mapped[str] = mapped_column(String(32))
    category: Mapped[str] = mapped_column(String(60))
    target_role_or_scene: Mapped[str] = mapped_column(String(160), default="")
    summary: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), default="OPEN")
    occurrence_count: Mapped[int] = mapped_column(Integer, default=0)
    first_review_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    latest_review_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    timeline: Mapped[list] = mapped_column(JSON_DOCUMENT, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class KnowledgeDocument(Base):
    """一篇可溯源的知识文档；向量空间标识用于避免跨模型比较。"""

    __tablename__ = "knowledge_documents"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    corpus_type: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(200))
    source_ref: Mapped[str] = mapped_column(String(240))
    age_band: Mapped[str] = mapped_column(String(40))
    tags: Mapped[list] = mapped_column(JSON_DOCUMENT, default=list)
    checksum_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    embedding_space: Mapped[str] = mapped_column(String(160), default="mock_hash:v1:1024")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class KnowledgeChunk(Base):
    """固定引用码定位一段知识，JSON 向量是双端通用的存储格式。"""

    __tablename__ = "knowledge_chunks"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True)
    chunk_code: Mapped[str] = mapped_column(String(32), unique=True)
    section_title: Mapped[str] = mapped_column(String(200))
    content: Mapped[str] = mapped_column(Text)
    keywords: Mapped[str] = mapped_column(String(300))
    embedding_json: Mapped[list] = mapped_column(JSON_DOCUMENT, default=list)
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
