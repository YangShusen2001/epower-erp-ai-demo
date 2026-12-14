from __future__ import annotations

from typing import Annotated

from fastapi import Depends, FastAPI, Request

from ai_service.config import AISettings
from ai_service.interfaces.erp import ERPAdapter
from ai_service.interfaces.knowledge import KnowledgeRetriever
from ai_service.interfaces.llm import LLMProviderRouter
from ai_service.interfaces.tools import ToolRegistry
from ai_service.services.audit import AuditLogger
from ai_service.services.conversions import ConversionService
from ai_service.services.drafts import DraftStore
from ai_service.services.tracking_agent import TrackingAgentService


def get_settings(request: Request) -> AISettings:
    return request.app.state.settings  # type: ignore[no-any-return]


def get_llm_router(request: Request) -> LLMProviderRouter:
    return request.app.state.llm_router  # type: ignore[no-any-return]


def get_erp_adapter(request: Request) -> ERPAdapter:
    return request.app.state.erp_adapter  # type: ignore[no-any-return]


def get_knowledge_retriever(request: Request) -> KnowledgeRetriever:
    return request.app.state.knowledge_retriever  # type: ignore[no-any-return]


def get_audit_logger(request: Request) -> AuditLogger:
    return request.app.state.audit_logger  # type: ignore[no-any-return]


def get_tool_registry(request: Request) -> ToolRegistry:
    return request.app.state.tool_registry  # type: ignore[no-any-return]


def get_tracking_agent_service(
    llm_router: Annotated[LLMProviderRouter, Depends(get_llm_router)],
    erp_adapter: Annotated[ERPAdapter, Depends(get_erp_adapter)],
    knowledge_retriever: Annotated[KnowledgeRetriever, Depends(get_knowledge_retriever)],
    audit_logger: Annotated[AuditLogger, Depends(get_audit_logger)],
) -> TrackingAgentService:
    return TrackingAgentService(
        llm_router=llm_router,
        erp_adapter=erp_adapter,
        knowledge_retriever=knowledge_retriever,
        audit_logger=audit_logger,
    )


def get_conversion_service(
    request: Request,
    llm_router: Annotated[LLMProviderRouter, Depends(get_llm_router)],
    erp_adapter: Annotated[ERPAdapter, Depends(get_erp_adapter)],
    knowledge_retriever: Annotated[KnowledgeRetriever, Depends(get_knowledge_retriever)],
    audit_logger: Annotated[AuditLogger, Depends(get_audit_logger)],
) -> ConversionService:
    return ConversionService(
        drafts=request.app.state.drafts,
        llm_router=llm_router,
        erp_adapter=erp_adapter,
        knowledge_retriever=knowledge_retriever,
        audit_logger=audit_logger,
    )


def get_optional_auth_header(request: Request) -> str | None:
    return request.headers.get("Authorization")


def attach_app_state(
    app: FastAPI,
    *,
    settings: AISettings,
    llm_router: LLMProviderRouter,
    erp_adapter: ERPAdapter,
    knowledge_retriever: KnowledgeRetriever,
    audit_logger: AuditLogger,
) -> None:
    app.state.drafts = DraftStore(settings.rag_persist_dir)
    app.state.settings = settings
    app.state.llm_router = llm_router
    app.state.erp_adapter = erp_adapter
    app.state.knowledge_retriever = knowledge_retriever
    app.state.audit_logger = audit_logger
