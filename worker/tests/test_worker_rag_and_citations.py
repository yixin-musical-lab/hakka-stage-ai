from dataclasses import dataclass
import math
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import WorkerSettings, get_settings
from app.database import Base
from app.models import KnowledgeChunk, KnowledgeDocument
from app.rag.citations import verify_citations
from app.rag.embedding import DIM, HASH_SPACE, EmbeddingEncoder, hash_vector
from app.rag.retriever import HybridRetriever, chunk_text


class WorkerRagTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite+pysqlite:///:memory:")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.db = self.enterContext(Session(engine))
        self.settings = WorkerSettings(rag_embedding_provider="mock_hash")
        self.retriever = HybridRetriever(self.db, self.settings)
        self.add_chunk("HK-009", "hakka_culture", "10-12", "五句板", "竹板歌的五句七字练习用手指点出韵脚。")
        self.add_chunk("HK-014", "hakka_culture", "8-10", "杯花舞", "合杯击出强拍，分开双手，保持个人手区。")
        self.add_chunk("SF-010", "child_stage_safety", "6-8", "6m×8m 托举", "禁止空中托举，保持伸臂间距。")
        self.add_chunk("EX-001", "pedagogy_exemplar", "all", "复盘观察", "记录学生在哪句提前入场。")
        self.db.commit()

    def add_chunk(self, code, corpus, age, heading, content):
        doc = KnowledgeDocument(id=uuid4(), title=heading, source_ref="课程样例", age_band=age, tags=[],
                                corpus_type=corpus, checksum_sha256=code.zfill(64))
        self.db.add(doc)
        self.db.flush()
        self.db.add(KnowledgeChunk(document_id=doc.id, chunk_code=code, section_title=heading, keywords=heading,
                                   content=content, embedding_json=hash_vector(chunk_text(heading, heading, heading, content))))

    def test_worker_hits_return_both_scores_and_respect_filters(self):
        for q, corpus, age, code in (("五句板", "hakka_culture", "10-12", "HK-009"),
                                     ("杯花舞", "hakka_culture", "8-10", "HK-014"),
                                     ("6m×8m 托举", "child_stage_safety", "6-8", "SF-010")):
            with self.subTest(query=q):
                first = self.retriever.search(q, top_k=1)[0]
                self.assertEqual(first.chunk_code, code)
                self.assertAlmostEqual(first.rrf_score, 2 / 61)
                self.assertGreater(first.dense_score, 0)
                self.assertGreater(first.sparse_score, 0)
                self.assertEqual([h.chunk_code for h in self.retriever.search(q, corpus, age)], [code])
        self.assertEqual(self.retriever.search("茶", "hakka_culture", "6-8"), [])

    def test_general_rules_are_opt_in(self):
        hits = self.retriever.search("复盘观察", age_band="6-8", include_general=True)
        self.assertEqual({h.age_band for h in hits}, {"6-8", "all"})
        self.assertEqual({h.age_band for h in self.retriever.search("复盘观察", age_band="6-8")}, {"6-8"})

    def test_grounding_checks_every_candidate_and_excerpt(self):
        hits = self.retriever.search("托举", "child_stage_safety")
        valid = {"notes": "教室动作 [SF-010]", "citations": [{"chunk_code": "SF-010", "excerpt": "禁止空中托举"}]}
        report = verify_citations(valid, hits)
        self.assertEqual((report["valid"], report["checked_count"]), (True, 2))
        self.assertEqual(report["checks"][1]["keyword_overlap"], 1)
        payload = {"nested": ["有编号 [HK-999]", {"code": "又见 [EX-998]"}],
                   "citations": [{"code": "[SF-010]", "quote": "用竹板说唱五句七字"}, "HK-009", "[EX-001]"]}
        report = verify_citations(payload, hits)
        self.assertFalse(report["valid"])
        self.assertEqual(set(report["invalid_codes"]), {"HK-999", "HK-009", "SF-010", "EX-001", "EX-998"})
        self.assertIn("excerpt_mismatch", [r["reason"] for r in report["checks"]])
        # 同样的文化编号在全库里真实存在，但本轮只召回安全条目，照样应拦截。
        self.assertFalse(verify_citations("[HK-014]", hits)["valid"])
        self.assertFalse(verify_citations({"citations": [{"excerpt": "禁止托举"}]}, hits)["valid"])
        self.assertTrue(verify_citations("尚未使用引文", [])["valid"])

        @dataclass
        class Proposal:
            citations: list[str]

        self.assertFalse(verify_citations(Proposal(["HK-999"]), hits)["valid"])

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

    def test_embedding_space_change_reencodes_candidates_without_mutation(self):
        doc = self.db.query(KnowledgeDocument).filter_by(title="杯花舞").one()
        doc.embedding_space = "qwen:test:1024"
        chunk = self.db.query(KnowledgeChunk).filter_by(document_id=doc.id).one()
        chunk.embedding_json = [0.0]*DIM
        self.db.commit()
        hit = self.retriever.search("杯花舞", "hakka_culture", "8-10")[0]
        self.assertGreater(hit.dense_score, 0)
        self.assertEqual(chunk.embedding_json, [0.0]*DIM)

    def test_hash_is_signed_normalized_and_local(self):
        with patch.dict("os.environ", {"RAG_EMBEDDING_PROVIDER": "auto", "QWEN_API_KEY": ""}):
            encoder = EmbeddingEncoder(get_settings())
        with patch("app.rag.embedding.urlopen", side_effect=AssertionError("离线查询不能访问网络")):
            space, (a, b, c) = encoder.encode(["杯花舞 手位 节奏", "杯花舞的手位和节奏", "硬地跪跳"])
        self.assertEqual(space, HASH_SPACE)
        self.assertEqual((len(a), a), (DIM, hash_vector("杯花舞 手位 节奏")))
        self.assertAlmostEqual(math.hypot(*a), 1.0)
        self.assertLess(min(a), 0)
        self.assertGreater(sum(x*y for x, y in zip(a, b)), sum(x*y for x, y in zip(a, c)))
        self.assertEqual(hash_vector("6m×8m"), hash_vector("6米 × 8米"))
