import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.harness import JSON_DOCUMENT


class AgentPatchProposal(Base):
    """工具只能暂存差异；审批时凭整份有效稿的哈希检测并发编辑。"""

    __tablename__ = "agent_patch_proposals"
    __table_args__ = (
        CheckConstraint(
            "target_type IN ('musical_script','song_adaptation','musical_fusion_plan','role_training_plan')",
            name="ck_agent_patch_target",
        ),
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
