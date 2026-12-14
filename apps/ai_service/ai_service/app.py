from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from ai_service.config import AISettings
from ai_service.dependencies import attach_app_state
from ai_service.interfaces.erp import ERPAdapter, ERPAdapterError, ERPNextAdapter
from ai_service.interfaces.knowledge import KnowledgeRetriever, SQLiteHybridKnowledgeRetriever
from ai_service.interfaces.llm import LLMProviderRouter, OpenAICompatibleLLMProvider
from ai_service.interfaces.tools import ToolRegistry, build_default_tool_registry
from ai_service.routers import (
    conversions_router,
    health_router,
    knowledge_router,
    tracking_router,
)
from ai_service.services.audit import AuditLogger
from ai_service.services.conversions import SchemaValidationError


def create_app(
    *,
    settings: AISettings | None = None,
    llm_router: LLMProviderRouter | None = None,
    erp_adapter: ERPAdapter | None = None,
    knowledge_retriever: KnowledgeRetriever | None = None,
    audit_logger: AuditLogger | None = None,
    tool_registry: ToolRegistry | None = None,
) -> FastAPI:
    """Create and wire the FastAPI AI sidecar application with pluggable interfaces."""
    cfg = settings or AISettings.from_env()

    if llm_router is None:
        primary_provider = OpenAICompatibleLLMProvider(
            base_url=cfg.llm_base_url,
            model_name=cfg.llm_model,
            api_key=cfg.llm_api_key,
            timeout_seconds=cfg.llm_timeout_seconds,
            is_local=False,
        )
        ollama_provider = OpenAICompatibleLLMProvider(
            base_url=cfg.ollama_base_url,
            model_name=cfg.ollama_model,
            api_key="ollama",
            timeout_seconds=cfg.llm_timeout_seconds,
            is_local=True,
            provider_name="ollama",
        )
        llm_router = LLMProviderRouter(
            primary=primary_provider,
            ollama=ollama_provider,
            default_mode=cfg.llm_provider,
        )

    if erp_adapter is None:
        erp_adapter = ERPNextAdapter(
            base_url=cfg.erpnext_base_url,
            site_name=cfg.erpnext_site_name,
            api_key=cfg.erpnext_api_key,
            api_secret=cfg.erpnext_api_secret,
            timeout_seconds=cfg.erpnext_timeout_seconds,
        )

    if knowledge_retriever is None:
        knowledge_retriever = SQLiteHybridKnowledgeRetriever(persist_dir=cfg.rag_persist_dir)

    if audit_logger is None:
        audit_logger = AuditLogger(log_path=cfg.audit_log_path)

    if tool_registry is None:
        tool_registry = build_default_tool_registry(erp_adapter)

    app = FastAPI(
        title="离散制造 ERP AI 转化与知识库旁路服务",
        version="0.1.0",
        description="提供非结构化单据转化草案、工程知识库 RAG 与只读智能跟单底座（无业务真相源）",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_allow_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    attach_app_state(
        app,
        settings=cfg,
        llm_router=llm_router,
        erp_adapter=erp_adapter,
        knowledge_retriever=knowledge_retriever,
        audit_logger=audit_logger,
    )
    app.state.tool_registry = tool_registry

    @app.exception_handler(ERPAdapterError)
    async def handle_erp_error(_request: Request, exc: ERPAdapterError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "exc_type": exc.exc_type},
        )

    @app.exception_handler(SchemaValidationError)
    async def handle_schema_error(_request: Request, exc: SchemaValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(ValueError)
    async def handle_value_error(_request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    app.include_router(health_router)
    app.include_router(knowledge_router)
    app.include_router(conversions_router)
    app.include_router(tracking_router)
    return app
