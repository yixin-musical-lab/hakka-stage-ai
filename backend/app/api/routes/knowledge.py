from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.rag.embedding import EmbeddingEncoder, EmbeddingError
from app.rag.retriever import HybridRetriever
from app.schemas.knowledge import AgeBand, CorpusType, KnowledgeHit, KnowledgeSeedResult
from app.services.knowledge_seed import sync_seed


router = APIRouter(prefix="/api/knowledge", tags=["课程知识库"])


@router.get("/search", response_model=list[KnowledgeHit], summary="混合检索客家非遗、少儿安全与教学范例")
def search_knowledge(
    q: str = Query(min_length=1, max_length=240, description="关键词或教学问题，例如“五句板押韵”"),
    corpus_type: CorpusType | None = Query(None, description="仅检索选定的语料类别"),
    age_band: AgeBand | None = Query(None, description="精确匹配年龄标签；省略时包含所有年龄段"),
    top_k: int = Query(5, ge=1, le=30, description="融合后最多返回的分块数"),
    db: Session = Depends(get_db),
):
    """分别取两路前十五名，按 RRF(k=60) 返回原文、可追溯出处及三项得分。"""

    try:
        return HybridRetriever(db, get_settings()).search(q, corpus_type, age_band, top_k)
    except EmbeddingError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/seed", response_model=KnowledgeSeedResult, summary="幂等同步内置课程知识库")
def seed_knowledge(db: Session = Depends(get_db)):
    """重新索引本次变更的文档及分块，并返回本轮同步计数。"""

    try:
        stats = sync_seed(db, EmbeddingEncoder(get_settings()))
        db.commit()
        return stats
    except EmbeddingError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
