from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from ai_service.dependencies import (
    get_optional_auth_header,
    get_tool_registry,
    get_tracking_agent_service,
)
from ai_service.interfaces.tools import ToolRegistry
from ai_service.schemas.tracking import (
    ReadOnlyToolInfo,
    SingleOrderDiagnoseRequest,
    TrackingAnalysisResponse,
    TrackingQueryRequest,
)
from ai_service.services.tracking_agent import TrackingAgentService

router = APIRouter(prefix="/api/v1/tracking", tags=["tracking"])


@router.get("/tools", response_model=list[ReadOnlyToolInfo])
def list_tracking_tools(
    registry: Annotated[ToolRegistry, Depends(get_tool_registry)],
) -> list[ReadOnlyToolInfo]:
    return [ReadOnlyToolInfo.model_validate(item) for item in registry.describe_tools()]


@router.post("/query", response_model=TrackingAnalysisResponse)
def query_tracking_agent(
    payload: TrackingQueryRequest,
    service: Annotated[TrackingAgentService, Depends(get_tracking_agent_service)],
    auth_header: Annotated[str | None, Depends(get_optional_auth_header)] = None,
) -> TrackingAnalysisResponse:
    return service.query(
        question=payload.question,
        tracker_name=payload.tracker_name,
        sales_order=payload.sales_order,
        include_reminder_draft=payload.include_reminder_draft,
        top_k=payload.top_k,
        provider_mode=payload.provider_mode,
        auth_header=auth_header,
    )


@router.post("/diagnose/{tracker_name}", response_model=TrackingAnalysisResponse)
def diagnose_single_order(
    tracker_name: str,
    payload: SingleOrderDiagnoseRequest,
    service: Annotated[TrackingAgentService, Depends(get_tracking_agent_service)],
    auth_header: Annotated[str | None, Depends(get_optional_auth_header)] = None,
) -> TrackingAnalysisResponse:
    return service.diagnose_tracker(
        tracker_name=tracker_name,
        question=payload.question,
        include_reminder_draft=payload.include_reminder_draft,
        top_k=payload.top_k,
        provider_mode=payload.provider_mode,
        auth_header=auth_header,
    )
