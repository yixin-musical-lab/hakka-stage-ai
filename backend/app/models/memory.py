import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Float, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.harness import JSON_DOCUMENT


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
