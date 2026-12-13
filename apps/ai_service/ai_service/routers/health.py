from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from ai_service.dependencies import get_llm_router
from ai_service.interfaces.llm import LLMProviderRouter

router = APIRouter(tags=["health"])


@router.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok", "service": "ai-service"}


@router.get("/api/v1/config/providers")
def get_provider_config(
    llm_router: Annotated[LLMProviderRouter, Depends(get_llm_router)],
) -> dict[str, Any]:
    return llm_router.describe()
