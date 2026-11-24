import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.harness import JSON_DOCUMENT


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
