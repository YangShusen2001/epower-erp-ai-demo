from __future__ import annotations

from pydantic import BaseModel, Field

from ai_service.interfaces.knowledge import KnowledgeCategory, KnowledgeChunkHit, KnowledgeDocument


class KnowledgeSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=20)
    category: KnowledgeCategory | None = None


class KnowledgeSearchResponse(BaseModel):
    query: str
    total_hits: int
    hits: list[KnowledgeChunkHit] = Field(default_factory=list)


class KnowledgeListResponse(BaseModel):
    total: int
    documents: list[KnowledgeDocument] = Field(default_factory=list)


class KnowledgeDeleteResponse(BaseModel):
    doc_id: str
    deleted: bool
