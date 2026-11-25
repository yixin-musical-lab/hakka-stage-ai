import asyncio
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit
from urllib.error import URLError

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user
from app.core.config import Settings
from app.core.database import Base, get_db
from app.core.schema_migrations import SCHEMA_MIGRATIONS, run_schema_migrations
from app.main import app, startup
from app.models import KnowledgeChunk, KnowledgeDocument
from app.rag.citations import verify_citations
from app.rag.embedding import DIM, HASH_SPACE, EmbeddingEncoder, EmbeddingError, hash_vector
from app.rag.retriever import HybridRetriever
from app.services.knowledge_seed import SEED_DIR, sync_seed


def request(method, url):
    """通过 ASGI 发起带查询参数的请求，复用实际鉴权依赖和响应 Schema。"""

    parts = urlsplit(url)
    scope = {"type": "http", "method": method, "path": parts.path, "root_path": "",
             "scheme": "http", "http_version": "1.1", "server": ("test", 80),
             "query_string": parts.query.encode(), "headers": []}
    messages = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        messages.append(message)

    asyncio.run(app(scope, receive, send))
    return messages[0]["status"], json.loads(b"".join(m["body"] for m in messages[1:]))


class HybridRagTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:", poolclass=StaticPool,
                                    connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        run_schema_migrations(self.engine)
        self.db = self.enterContext(Session(self.engine))
        self.settings = Settings(rag_embedding_provider="mock_hash")
        self.encoder = EmbeddingEncoder(self.settings)
        self.retriever = HybridRetriever(self.db, self.settings)
        self.enterContext(patch.dict(os.environ, {"RAG_EMBEDDING_PROVIDER": "mock_hash"}))

    def test_seed_counts_checksums_and_unchanged_vectors(self):
        first = sync_seed(self.db, self.encoder)
        self.assertGreaterEqual(first["documents"], 25)
        self.assertGreaterEqual(first["chunks"], 60)
        self.assertEqual(first["created"], first["documents"])
        self.db.commit()
        with patch.object(self.encoder, "encode", side_effect=AssertionError("未变更文档不应重复编码")):
            second = sync_seed(self.db, self.encoder)
        self.assertEqual(second["skipped"], first["created"])
        self.assertEqual(self.db.scalar(select(func.count(KnowledgeChunk.id))), first["chunks"])
        self.assertEqual(self.db.scalar(select(func.count(KnowledgeDocument.id))), first["documents"])
        self.assertEqual(len(set(self.db.scalars(select(KnowledgeChunk.chunk_code)))), first["chunks"])
        for embedding in self.db.scalars(select(KnowledgeChunk.embedding_json)):
            self.assertEqual(len(embedding), 1024)
            self.assertAlmostEqual(sum(x*x for x in embedding), 1.0)
        raw = json.loads((SEED_DIR / "hakka_culture.json").read_text("utf-8"))[0]
        canonical = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        self.assertIn(hashlib.sha256(canonical).hexdigest(), self.db.scalars(select(KnowledgeDocument.checksum_sha256)).all())

    def test_changed_document_replaces_only_its_chunks_and_failure_is_atomic(self):
        docs = json.loads((SEED_DIR / "hakka_culture.json").read_text("utf-8"))[:2]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.json"
            path.write_text(json.dumps(docs), encoding="utf-8")
            sync_seed(self.db, self.encoder, path.parent)
            self.db.commit()
            before = self.db.execute(select(KnowledgeChunk.id, KnowledgeChunk.embedding_json)
                                     .where(KnowledgeChunk.chunk_code == "HK-001")).one()
            docs[0]["title"] = "月亮意象的新教案"
            docs[0]["chunks"].pop()
            docs[0]["chunks"][0]["content"] = "先拍月亮的长音，再进入童谣。"
            path.write_text(json.dumps(docs), encoding="utf-8")
            with patch.object(self.encoder, "encode", side_effect=EmbeddingError("模拟失败")), self.assertRaises(EmbeddingError):
                sync_seed(self.db, self.encoder, path.parent)
            self.db.rollback()
            self.assertEqual(self.db.scalar(select(func.count(KnowledgeChunk.id))), 4)
            stats = sync_seed(self.db, self.encoder, path.parent)
            self.assertEqual((stats["created"], stats["updated"], stats["skipped"]), (0, 1, 1))
            after = self.db.execute(select(KnowledgeChunk.id, KnowledgeChunk.embedding_json)
                                    .where(KnowledgeChunk.chunk_code == "HK-001")).one()
            self.assertEqual(before.id, after.id)
            self.assertNotEqual(before.embedding_json, after.embedding_json)
            self.assertNotIn("HK-002", self.db.scalars(select(KnowledgeChunk.chunk_code)).all())

    @unittest.skipUnless(os.getenv("RAG_TEST_POSTGRES_URL"), "可设置临时 pgvector 测试库以执行真实 DDL")
    def test_pg16_writable_vector_backfill_and_index(self):
        engine = create_engine(os.environ["RAG_TEST_POSTGRES_URL"])
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            conn.execute(text("CREATE TEMP TABLE knowledge_chunks (embedding_json jsonb) ON COMMIT DROP"))
            vector = json.dumps([1.0] + [0.0]*1023)
            conn.execute(text("INSERT INTO knowledge_chunks VALUES (CAST(:vec AS jsonb)), ('[]')"), {"vec": vector})
            migration = next(m for m in SCHEMA_MIGRATIONS if m.version == "20261124_03_knowledge_vector")
            for _ in range(2):
                for sql in migration.statements:
                    conn.execute(text(sql))
            self.assertEqual(conn.scalar(text("SELECT count(embedding) FROM knowledge_chunks")), 1)
            self.assertEqual(conn.scalar(text("SELECT max(vector_dims(embedding)) FROM knowledge_chunks")), 1024)
            conn.execute(text("UPDATE knowledge_chunks SET embedding = CAST(:vec AS vector(1024))"), {"vec": vector})
            self.assertEqual(conn.scalar(text("SELECT count(embedding) FROM knowledge_chunks")), 2)

    def test_general_age_filter_reaches_both_channels(self):
        sync_seed(self.db, self.encoder)
        args = ("闭灯奔跑交叉", "child_stage_safety", "6-8")
        self.assertTrue(all(h.age_band == "6-8" for h in self.retriever.search(*args)))
        hits = self.retriever.search(*args, include_general=True)
        general = next(h for h in hits if h.chunk_code == "SF-012")
        self.assertIsNotNone(general.dense_score)
        self.assertIsNotNone(general.sparse_score)

    def test_rrf_first_three_include_grounded_culture_and_safety(self):
        sync_seed(self.db, self.encoder)
        cases = [
            ("五句板", "hakka_culture", "10-12", {"HK-009", "HK-010"}),
            ("杯花舞", "hakka_culture", "8-10", {"HK-014", "HK-015"}),
            ("6m×8m 托举", "child_stage_safety", "6-8", {"SF-010"}),
            ("连续后手翻", "child_stage_safety", "6-8", {"SF-008"}),
            ("落水天 雨点", "hakka_culture", None, {"HK-003", "HK-004"}),
            ("围龙屋 半圆", "hakka_culture", None, {"HK-022"}),
            ("边唱边跳 换气", "child_stage_safety", "8-10", {"SF-005"}),
            ("分角色排练口令", "pedagogy_exemplar", None, {"EX-003"}),
        ]
        for q, corpus, age, relevant in cases:
            with self.subTest(q=q):
                hits = self.retriever.search(q, corpus, age, 3)
                self.assertTrue(any(h.chunk_code in relevant and h.dense_score is not None and h.sparse_score is not None
                                    for h in hits))
                self.assertTrue(all(h.corpus_type == corpus and (age is None or h.age_band == age) for h in hits))
                self.assertEqual([h.rrf_score for h in hits], sorted([h.rrf_score for h in hits], reverse=True))
        sole = self.retriever.search("6m×8m 托举", "child_stage_safety", "6-8", 1)[0]
        self.assertAlmostEqual(sole.rrf_score, 2 / 61)
        self.assertEqual(self.retriever.search("HK-009", top_k=1)[0].chunk_code, "HK-009")
        self.assertTrue(verify_citations("教室分组 [SF-010]", [sole])["valid"])
        self.assertFalse(verify_citations("错误 [HK-999]", [sole])["valid"])
        self.assertFalse(verify_citations("[HK-009]", [sole])["valid"])

    def test_citation_punctuation_bare_codes_and_excerpt_pairing(self):
        hits = {"SF-009": "屈膝停顿，避免硬地跪跳", "SF-010": "维持一臂间距"}
        valid = verify_citations("依据（SF-009）、SF-009/SF-010以及[SF-010]。", hits)
        self.assertTrue(valid["valid"])
        self.assertEqual(valid["checked_count"], 4)
        report = verify_citations({"notes": "依据（SF-009）及HK-999",
            "citations": [{"chunk_code": "（SF-010）", "excerpt": "月下山歌轮唱"}]}, hits)
        self.assertEqual(report["invalid_codes"], ["HK-999", "SF-010"])
        self.assertEqual(report["checks"][-1]["reason"], "excerpt_mismatch")
        self.assertEqual(verify_citations("xSF-009 SF-0091 SF-009_suffix", hits)["checked_count"], 0)
        self.assertFalse(verify_citations("[SF-09]", hits)["valid"])

    def test_auto_fallback_does_not_rewrite_unchanged_chunks_during_outage(self):
        sync_seed(self.db, self.encoder)
        self.db.commit()
        affected = self.db.execute(select(KnowledgeChunk.id, KnowledgeChunk.created_at)).all()
        auto = EmbeddingEncoder(Settings(qwen_api_key="test-only"))
        with patch("app.rag.embedding.urlopen", side_effect=URLError("超时")):
            stats = sync_seed(self.db, auto)
        self.assertEqual((stats["created"], stats["updated"], stats["skipped"]), (0, 0, stats["documents"]))
        self.assertEqual(set(affected), set(self.db.execute(select(KnowledgeChunk.id, KnowledgeChunk.created_at))))

    def test_remote_service_contract_and_fallback_without_network(self):
        settings = Settings(rag_embedding_provider="auto", qwen_api_key="test-only")
        encoder = EmbeddingEncoder(settings)
        def response(req, timeout):
            body = json.loads(req.data)
            self.assertEqual((body["dimensions"], body["model"]), (1024, "text-embedding-v3"))
            self.assertTrue(req.full_url.endswith("/embeddings"))
            rows = [{"index": i, "embedding": [0]*i + [2] + [0]*(DIM-i-1)} for i in range(len(body["input"]))]
            return io.BytesIO(json.dumps({"data": rows[::-1]}).encode())
        with patch("app.rag.embedding.urlopen", side_effect=response) as call:
            space, vectors = encoder.encode(["词"]*11)
            self.assertEqual(call.call_count, 2)
            self.assertEqual(space, "qwen:text-embedding-v3:1024")
            self.assertEqual((vectors[0][0], vectors[1][1]), (1.0, 1.0))
        with patch("app.rag.embedding.urlopen", side_effect=URLError("临时不可用")):
            self.assertEqual(encoder.encode(["杯花舞"]), (HASH_SPACE, [hash_vector("杯花舞")]))
            settings.rag_embedding_provider = "qwen"
            with self.assertRaises(EmbeddingError):
                EmbeddingEncoder(settings).encode(["杯花舞"])

    def test_empty_startup_and_protected_routes(self):
        def session_override():
            with Session(self.engine) as db:
                yield db

        paths = app.openapi()["paths"]
        for method, path in (("GET", "/api/knowledge/search"), ("POST", "/api/knowledge/seed")):
            op = paths[path][method.lower()]
            self.assertIn({"BearerAuth": []}, op["security"])
            self.assertIn("知识库" if method == "POST" else "检索", op["summary"])
            self.assertEqual(request(method, path)[0], 401)
        with patch("app.main.init_db"), patch("app.main.ensure_bootstrap_account"), patch(
            "app.services.knowledge_seed.SessionLocal", sessionmaker(self.engine)
        ):
            startup()
            with patch("app.services.knowledge_seed._read_documents", side_effect=AssertionError("启动只灌空库")):
                startup()
        with patch.dict(app.dependency_overrides, {get_db: session_override, get_current_user: lambda: SimpleNamespace()}):
            status, data = request("POST", "/api/knowledge/seed")
            self.assertEqual(status, 200)
            self.assertEqual(data["skipped"], data["documents"])
            status, hits = request("GET", "/api/knowledge/search?" + urlencode({"q": "五句板", "top_k": 2}))
            self.assertEqual((status, len(hits)), (200, 2))
            self.assertEqual(set(hits[0]), {"chunk_code", "title", "source_ref", "corpus_type", "age_band",
                                            "content", "dense_score", "sparse_score", "rrf_score"})
            for params in ({"q": "  "}, {"q": "a", "top_k": 31}, {"q": "a", "age_band": "unknown"}):
                self.assertEqual(request("GET", "/api/knowledge/search?" + urlencode(params))[0], 422)
