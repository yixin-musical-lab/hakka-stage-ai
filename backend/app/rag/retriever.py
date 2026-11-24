"""两端镜像的候选召回与 RRF 排序，在各自容器内只依赖 SQLAlchemy 和标准库。"""

import json
import math
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import KnowledgeChunk, KnowledgeDocument
from app.rag.embedding import HASH_SPACE, EmbeddingEncoder, hash_vector, normalized, tokens


RECALL_LIMIT = 15
RRF_K = 60
CORPORA = ("hakka_culture", "child_stage_safety", "pedagogy_exemplar")
AGE_BANDS = ("6-8", "8-10", "10-12", "all")


@dataclass(frozen=True)
class SearchHit:
    chunk_code: str
    corpus_type: str
    title: str
    source_ref: str
    age_band: str
    content: str
    dense_score: float | None
    sparse_score: float | None
    rrf_score: float


def chunk_text(title: str, section_title: str, keywords: str, content: str) -> str:
    """编码时保留题名、节名与术语，短查询也能与段落主题对齐。"""

    return " ".join((title, section_title, keywords, content))


def _bm25(rows, query: str) -> list[tuple[str, float]]:
    """在过滤后的集合上计算 BM25，重复题名和关键词提高字段权重。"""

    counts = []
    frequency = Counter()
    for row in rows:
        heading = f"{row.title} {row.section_title} {row.keywords}"
        counter = Counter(tokens(f"{heading} {heading} {row.content} {row.chunk_code}"))
        counts.append(counter)
        frequency.update(counter.keys())
    lengths = [c.total() for c in counts]
    average = sum(lengths) / max(len(rows), 1) or 1
    words = set(tokens(query))
    scores = []
    needle = normalized(query)
    for row, counter, length in zip(rows, counts, lengths):
        score = 0.0
        for word in sorted(words.intersection(counter)):
            idf = math.log1p((len(rows) - frequency[word] + 0.5) / (frequency[word] + 0.5))
            tf = counter[word]
            score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * length / average))
        if needle == row.chunk_code.lower():
            score += 100
        if needle in normalized(row.title) or needle in normalized(row.keywords):
            score += 3
        if score > 0:
            scores.append((row.chunk_code, score))
    return sorted(scores, key=lambda pair: (-pair[1], pair[0]))[:RECALL_LIMIT]


class HybridRetriever:
    def __init__(self, db: Session, settings):
        self.db = db
        self.encoder = EmbeddingEncoder(settings)

    def search(self, q: str, corpus_type: str | None = None, age_band: str | None = None,
               top_k: int = 5, include_general: bool = False) -> list[SearchHit]:
        q = q.strip()
        if not q or len(q) > 240 or not tokens(q):
            raise ValueError("检索词需包含中文、字母或数字，长度为 1～240 字符")
        if corpus_type is not None and corpus_type not in CORPORA:
            raise ValueError("未知知识库类别")
        if age_band is not None and age_band not in AGE_BANDS:
            raise ValueError("未知年龄段")
        if not 1 <= top_k <= 30:
            raise ValueError("返回条数须在 1～30 之间")

        doc = KnowledgeDocument
        # 向量空间探测和两条召回通道使用同一年龄集合，避免通用安全规则被单路漏掉。
        ages = (age_band, "all") if include_general and age_band not in (None, "all") else (age_band,)
        space_query = select(doc.embedding_space).distinct()
        if corpus_type is not None:
            space_query = space_query.where(doc.corpus_type == corpus_type)
        if age_band is not None:
            space_query = space_query.where(doc.age_band.in_(ages))
        ages = ages if age_band is not None else ()
        spaces = set(self.db.scalars(space_query))
        if not spaces:
            return []
        # 库中只有哈希向量时不必发送远程请求；模型切换或服务回退后，也必须在同一空间比较。
        if spaces == {HASH_SPACE} or len(spaces) > 1:
            space, vector = HASH_SPACE, hash_vector(q)
        else:
            space, (vector,) = self.encoder.encode([q])
        stored_space_matches = spaces == {space}
        if not stored_space_matches:
            space, vector = HASH_SPACE, hash_vector(q)
        pg = self.db.get_bind().dialect.name == "postgresql"
        if pg:
            dense, sparse = self._postgres(q, vector, space, corpus_type, ages, stored_space_matches)
        else:
            rows = self._rows(corpus_type, ages)
            dense = self._cosine(rows, vector, space)
            sparse = _bm25(rows, q)

        # 只按各通道名次融合；不同数据库的 BM25 与 ts_rank_cd 原始分数不能直接相加。
        fused: Counter[str] = Counter()
        for channel in (dense, sparse):
            for rank, (code, _) in enumerate(channel, 1):
                fused[code] += 1 / (RRF_K + rank)
        codes = sorted(fused, key=lambda code: (-fused[code], code.lower() != normalized(q), code))[:top_k]
        if not codes:
            return []
        doc, chunk = KnowledgeDocument, KnowledgeChunk
        details = self.db.execute(select(chunk.chunk_code, doc.corpus_type, doc.title, doc.source_ref,
                                         doc.age_band, chunk.content).join_from(chunk, doc)
                                  .where(chunk.chunk_code.in_(codes))).mappings()
        chunks = {row["chunk_code"]: row for row in details}
        dense_scores, sparse_scores = dict(dense), dict(sparse)
        return [SearchHit(**chunks[code], dense_score=dense_scores.get(code), sparse_score=sparse_scores.get(code),
                          rrf_score=fused[code]) for code in codes if code in chunks]

    def _rows(self, corpus_type, ages):
        doc, chunk = KnowledgeDocument, KnowledgeChunk
        statement = select(chunk.chunk_code, doc.title, chunk.section_title, chunk.keywords, chunk.content,
                           chunk.embedding_json, doc.embedding_space).join_from(chunk, doc)
        if corpus_type is not None:
            statement = statement.where(doc.corpus_type == corpus_type)
        if ages:
            statement = statement.where(doc.age_band.in_(ages))
        return self.db.execute(statement).all()

    @staticmethod
    def _cosine(rows, vector, space):
        scores = []
        for row in rows:
            embedding = row.embedding_json
            if row.embedding_space != space and space == HASH_SPACE:
                embedding = hash_vector(chunk_text(row.title, row.section_title, row.keywords, row.content))
            if len(embedding) != len(vector):
                continue
            # 查询向量已归一化。分块端重新计算模长，兼容其他客户端写入的原始向量。
            norm = math.hypot(*embedding)
            if norm:
                score = sum(x * y for x, y in zip(vector, embedding)) / norm
                scores.append((row.chunk_code, score))
        return sorted(scores, key=lambda pair: (-pair[1], pair[0]))[:RECALL_LIMIT]

    def _postgres(self, q, vector, space, corpus_type, ages, stored_space_matches):
        # 拼接的片段只取自固定字段名；查询文本、向量和过滤值一律绑定参数。
        source = " FROM knowledge_chunks c JOIN knowledge_documents d ON d.id = c.document_id WHERE TRUE"
        params = {"space": space, "vec": json.dumps(vector), "limit": RECALL_LIMIT,
                  "needle": normalized(q), "tsquery": " | ".join(sorted(set(tokens(q))))}
        if corpus_type is not None:
            source += " AND d.corpus_type = :corpus_type"
            params["corpus_type"] = corpus_type
        if ages:
            source += " AND d.age_band = ANY(:ages)"
            params["ages"] = list(ages)
        columns = set(self.db.scalars(text(
            "SELECT attname FROM pg_attribute WHERE attrelid = 'knowledge_chunks'::regclass "
            "AND attname IN ('embedding', 'search_tsv') AND NOT attisdropped"
        )))
        if "search_tsv" not in columns:
            # Worker 可先独立 create_all；后端迁移完成之前也能读取便携表。
            rows = self._rows(corpus_type, ages)
            return self._cosine(rows, vector, space), _bm25(rows, q)
        if "embedding" in columns and stored_space_matches:
            distance = "c.embedding <=> CAST(:vec AS vector)"
            # 内层只按距离运算符排序，保持 HNSW 索引可用；边界同距项由外层按引用码定序。
            neighbors = (
                f"SELECT c.chunk_code, {distance} AS distance" + source
                + " AND d.embedding_space = :space AND c.embedding IS NOT NULL"
                + " ORDER BY distance FETCH FIRST (:limit) ROWS WITH TIES"
            )
            dense = self.db.execute(text(
                f"SELECT chunk_code, 1 - distance AS score FROM ({neighbors}) AS neighbors"
                " ORDER BY distance, chunk_code LIMIT :limit"
            ), params).all()
        else:
            dense = self._cosine(self._rows(corpus_type, ages), vector, space)

        # GIN 查中文 N-gram 的并集，覆盖题名和正文；原样命中编号、题名、关键词另加权。
        tsquery = "to_tsquery('simple', :tsquery)"
        exact = "lower(c.chunk_code) = :needle"
        phrase = "(strpos(lower(d.title), :needle) > 0 OR strpos(lower(c.keywords), :needle) > 0)"
        sparse = self.db.execute(text(
            f"SELECT c.chunk_code, coalesce(ts_rank_cd(c.search_tsv, {tsquery}), 0)"
            f" + CASE WHEN {exact} THEN 100 ELSE 0 END + CASE WHEN {phrase} THEN 3 ELSE 0 END AS score"
            + source + f" AND (c.search_tsv @@ {tsquery} OR {exact} OR {phrase})"
            + " ORDER BY score DESC, c.chunk_code LIMIT :limit"
        ), params).all()
        return dense, sparse
