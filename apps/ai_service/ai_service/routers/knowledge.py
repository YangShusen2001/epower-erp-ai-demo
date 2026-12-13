from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from ai_service.dependencies import get_knowledge_retriever
from ai_service.interfaces.knowledge import (
    KnowledgeCategory,
    KnowledgeDocument,
    KnowledgeDocumentInput,
    KnowledgeRetriever,
)
from ai_service.schemas.knowledge import (
    KnowledgeDeleteResponse,
    KnowledgeListResponse,
    KnowledgeSearchRequest,
    KnowledgeSearchResponse,
)
from ai_service.services.file_parser import parse_unstructured_input

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])


@router.post("/documents", response_model=KnowledgeDocument)
def ingest_knowledge_document(
    payload: KnowledgeDocumentInput,
    retriever: Annotated[KnowledgeRetriever, Depends(get_knowledge_retriever)],
) -> KnowledgeDocument:
    return retriever.ingest_document(payload)


@router.post("/documents/upload", response_model=KnowledgeDocument)
async def upload_knowledge_document(
    title: Annotated[str, Form(...)],
    category: Annotated[KnowledgeCategory, Form(...)],
    retriever: Annotated[KnowledgeRetriever, Depends(get_knowledge_retriever)],
    tags: Annotated[str, Form()] = "",
    raw_text: Annotated[str, Form()] = "",
    file: Annotated[UploadFile | None, File()] = None,
) -> KnowledgeDocument:
    file_bytes = await file.read() if file is not None else None
    filename = file.filename if file is not None else None
    parsed = parse_unstructured_input(
        raw_text=raw_text,
        filename=filename,
        file_bytes=file_bytes,
        allow_markdown=True,
    )
    tag_list = [t.strip() for t in tags.replace("，", ",").split(",") if t.strip()]
    return retriever.ingest_document(
        KnowledgeDocumentInput(
            title=title,
            category=category,
            content=parsed.raw_text,
            source_name=filename or "手工文本导入",
            tags=tag_list,
        )
    )


@router.get("/documents", response_model=KnowledgeListResponse)
def list_knowledge_documents(
    retriever: Annotated[KnowledgeRetriever, Depends(get_knowledge_retriever)],
    category: KnowledgeCategory | None = None,
) -> KnowledgeListResponse:
    docs = retriever.list_documents(category=category)
    return KnowledgeListResponse(total=len(docs), documents=docs)


@router.delete("/documents/{doc_id}", response_model=KnowledgeDeleteResponse)
def delete_knowledge_document(
    doc_id: str,
    retriever: Annotated[KnowledgeRetriever, Depends(get_knowledge_retriever)],
) -> KnowledgeDeleteResponse:
    deleted = retriever.delete_document(doc_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"未找到知识文档：{doc_id}")
    return KnowledgeDeleteResponse(doc_id=doc_id, deleted=True)


@router.post("/search", response_model=KnowledgeSearchResponse)
def search_knowledge_base(
    payload: KnowledgeSearchRequest,
    retriever: Annotated[KnowledgeRetriever, Depends(get_knowledge_retriever)],
) -> KnowledgeSearchResponse:
    hits = retriever.search(payload.query, top_k=payload.top_k, category=payload.category)
    return KnowledgeSearchResponse(
        query=payload.query,
        total_hits=len(hits),
        hits=hits,
    )
