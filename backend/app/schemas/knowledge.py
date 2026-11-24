from typing import Literal

from pydantic import Field

from app.schemas.base import ApiSchema


CorpusType = Literal["hakka_culture", "child_stage_safety", "pedagogy_exemplar"]
AgeBand = Literal["6-8", "8-10", "10-12", "all"]


class KnowledgeHit(ApiSchema):
    chunk_code: str = Field(description="本轮召回的引用码，如 HK-009")
    corpus_type: CorpusType = Field(description="非遗文化、少儿安全或教学范例")
    title: str = Field(description="来源文档题名")
    source_ref: str = Field(description="资料出处或原创教学示例来源")
    age_band: AgeBand = Field(description="适用年龄段，all 表示全龄")
    content: str = Field(description="可供核验引用的分块原文")
    dense_score: float | None = Field(description="余弦相似度，未进稠密前十五名时为空")
    sparse_score: float | None = Field(description="全文或 BM25 分数，未进稀疏前十五名时为空")
    rrf_score: float = Field(description="按两路入选名次计算的倒数秩融合分数")


class KnowledgeSeedResult(ApiSchema):
    documents: int = Field(description="此次内置资料清单的文档总数")
    chunks: int = Field(description="此次内置资料清单的分块总数")
    created: int = Field(description="首次导入的文档数")
    updated: int = Field(description="内容或向量空间改变后重新索引的文档数")
    skipped: int = Field(description="内容与向量空间均未改变的文档数")
