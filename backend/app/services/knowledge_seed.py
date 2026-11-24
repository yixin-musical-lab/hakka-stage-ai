"""从镜像内的课程资料同步知识库，整批替换在调用方的一次事务内完成。"""

import hashlib
import json
import re
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models import KnowledgeChunk, KnowledgeDocument
from app.rag.embedding import EmbeddingEncoder, tokens
from app.rag.retriever import AGE_BANDS, chunk_text


SEED_DIR = Path(__file__).resolve().parents[1] / "data" / "knowledge_seed"
PREFIXES = {"hakka_culture": "HK", "child_stage_safety": "SF", "pedagogy_exemplar": "EX"}


def _read_documents(directory: Path):
    """读包时先校验业务键和引用码，防止误编的资料覆盖另一篇文档。"""

    docs, keys, codes = [], set(), set()
    for path in sorted(directory.glob("*.json")):
        for doc in json.loads(path.read_text(encoding="utf-8")):
            key = doc["key"]
            if key in keys or not doc["chunks"] or doc["age_band"] not in AGE_BANDS:
                raise ValueError(f"知识文档业务键、年龄段或分块有误：{key}")
            keys.add(key)
            prefix = PREFIXES[doc["corpus_type"]]
            for chunk in doc["chunks"]:
                code = chunk["chunk_code"]
                if code in codes or not re.fullmatch(prefix + "-[0-9]{3}", code) or not chunk["content"].strip():
                    raise ValueError(f"知识分块编号重复、类别不符或正文为空：{code}")
                codes.add(code)
            docs.append(doc)
    if not docs:
        raise ValueError(f"未找到内置知识资料：{directory}")
    return docs


def sync_seed(db: Session, encoder: EmbeddingEncoder, directory: Path = SEED_DIR, *, only_if_empty=False) -> dict:
    """按稳定文档键定位，内容摘要和编码空间均未变时跳过全部编码与写入。"""

    pg = db.get_bind().dialect.name == "postgresql"
    if pg:
        # 串行化多副本首次启动和同时点击同步的请求；事务提交或回滚时自动释放。
        db.execute(text("SELECT pg_advisory_xact_lock(82361471)"))
    if only_if_empty and db.scalar(select(KnowledgeDocument.id).limit(1)) is not None:
        return {}
    docs = _read_documents(directory)
    stats = {"documents": len(docs), "chunks": sum(len(doc["chunks"]) for doc in docs),
             "created": 0, "updated": 0, "skipped": 0}
    changes = []
    inputs = []
    for doc in docs:
        document_id = uuid5(NAMESPACE_URL, "urn:hakka-stage:knowledge:" + doc["key"])
        record = db.get(KnowledgeDocument, document_id)
        canonical = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        checksum = hashlib.sha256(canonical.encode()).hexdigest()
        if record and record.checksum_sha256 == checksum and record.embedding_space == encoder.space:
            stats["skipped"] += 1
            continue
        changes.append((record or KnowledgeDocument(id=document_id), doc, checksum))
        inputs.extend(chunk_text(doc["title"], c["section_title"], c["keywords"], c["content"]) for c in doc["chunks"])
    if not changes:
        return stats

    # 先编码再落库。显式百炼模式异常时旧资料完整保留；auto 模式整批回退到同一哈希空间。
    space, vectors = encoder.encode(inputs)
    # 配置了 auto 时，实际返回的可能仍是旧哈希空间。此时再次同步只重试远端，
    # 不改动已匹配的文档及分块，也不把它们误计为更新。
    pending = []
    offset = 0
    for record, doc, checksum in changes:
        end = offset + len(doc["chunks"])
        if record.checksum_sha256 == checksum and record.embedding_space == space:
            stats["skipped"] += 1
        else:
            stats["updated" if record.checksum_sha256 else "created"] += 1
            pending.append((record, doc, checksum, vectors[offset:end]))
        offset = end
    if not pending:
        return stats
    db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id.in_([item[0].id for item in pending])))
    has_vector = pg and db.scalar(text(
        "SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid='knowledge_chunks'::regclass "
        "AND attname='embedding' AND NOT attisdropped)"
    ))
    search_rows = []
    for record, doc, checksum, document_vectors in pending:
        record.checksum_sha256 = checksum
        record.embedding_space = space
        for field in ("corpus_type", "title", "source_ref", "age_band", "tags"):
            setattr(record, field, doc[field])
        db.add(record)
        db.flush()
        for section, vector in zip(doc["chunks"], document_vectors, strict=True):
            code = section["chunk_code"]
            db.add(KnowledgeChunk(id=uuid5(record.id, code), document_id=record.id,
                                  embedding_json=vector, **section))
            if pg:
                heading = f"{doc['title']} {section['section_title']} {section['keywords']} {code}"
                params = {"code": code, "heading": " ".join(tokens(heading)), "body": " ".join(tokens(section["content"]))}
                if has_vector:
                    params["vec"] = json.dumps(vector)
                search_rows.append(params)
    db.flush()
    if search_rows:
        # 两个索引与便携 JSON 在同一事务更新。旧镜像没有 vector 类型，不能解析该类型转换。
        vector_assignment = ", embedding = CAST(:vec AS vector(1024))" if has_vector else ""
        db.execute(text("""
            UPDATE knowledge_chunks SET search_tsv =
                setweight(to_tsvector('simple', :heading), 'A') || setweight(to_tsvector('simple', :body), 'D')
        """ + vector_assignment + " WHERE chunk_code = :code"), search_rows)
    return stats


def seed_if_empty() -> None:
    """FastAPI 启动只初始化空库，非空库的显式同步由教师触发。"""

    with SessionLocal.begin() as db:
        sync_seed(db, EmbeddingEncoder(get_settings()), only_if_empty=True)
