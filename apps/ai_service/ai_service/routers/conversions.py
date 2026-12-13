from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, UploadFile

from ai_service.dependencies import (
    get_audit_logger,
    get_conversion_service,
    get_erp_adapter,
    get_optional_auth_header,
)
from ai_service.interfaces.erp import ERPAdapter, MasterDataSnapshot
from ai_service.interfaces.llm import RequestedProviderMode
from ai_service.schemas.common import AuditMetricEntry
from ai_service.schemas.conversions import (
    BOMConfirmRequest,
    BOMConfirmResponse,
    BOMConvertRequest,
    BOMConvertResponse,
    PricingConfirmRequest,
    PricingConfirmResponse,
    PricingConvertResponse,
    SOConfirmRequest,
    SOConfirmResponse,
    SOConvertResponse,
)
from ai_service.services.audit import AuditLogger
from ai_service.services.conversions import ConversionService
from ai_service.services.file_parser import parse_unstructured_input

router = APIRouter(prefix="/api/v1", tags=["conversions"])


@router.get("/erp/trackers")
def list_erp_trackers(
    erp_adapter: Annotated[ERPAdapter, Depends(get_erp_adapter)],
    auth_header: Annotated[str | None, Depends(get_optional_auth_header)],
    sales_order: str | None = None,
    current_stage: str | None = None,
    customer: str | None = None,
) -> list[dict[str, Any]]:
    return erp_adapter.list_trackers(
        sales_order=sales_order,
        current_stage=current_stage,
        customer=customer,
        auth_header=auth_header,
    )


@router.get("/erp/trackers/{tracker_name}/pricing-workbench")
def get_erp_pricing_workbench(
    tracker_name: str,
    erp_adapter: Annotated[ERPAdapter, Depends(get_erp_adapter)],
    auth_header: Annotated[str | None, Depends(get_optional_auth_header)],
) -> dict[str, Any]:
    return erp_adapter.get_pr_pricing_workbench(tracker_name, auth_header=auth_header)


@router.get("/erp/master-data", response_model=MasterDataSnapshot)
def get_erp_master_data(
    erp_adapter: Annotated[ERPAdapter, Depends(get_erp_adapter)],
    auth_header: Annotated[str | None, Depends(get_optional_auth_header)],
) -> MasterDataSnapshot:
    return erp_adapter.get_master_data(auth_header=auth_header)


@router.post("/conversions/so/draft", response_model=SOConvertResponse)
async def convert_so_draft(
    service: Annotated[ConversionService, Depends(get_conversion_service)],
    auth_header: Annotated[str | None, Depends(get_optional_auth_header)],
    raw_text: Annotated[str, Form()] = "",
    provider_mode: Annotated[RequestedProviderMode, Form()] = "default",
    allow_fallback: Annotated[bool, Form()] = True,
    file: Annotated[UploadFile | None, File()] = None,
) -> SOConvertResponse:
    file_bytes = await file.read() if file is not None else None
    filename = file.filename if file is not None else None
    parsed = parse_unstructured_input(
        raw_text=raw_text,
        filename=filename,
        file_bytes=file_bytes,
    )
    return service.draft_sales_order(
        parsed,
        provider_mode=provider_mode,
        allow_fallback=allow_fallback,
        auth_header=auth_header,
    )


@router.post("/conversions/so/confirm", response_model=SOConfirmResponse)
def confirm_so_write(
    payload: SOConfirmRequest,
    service: Annotated[ConversionService, Depends(get_conversion_service)],
    auth_header: Annotated[str | None, Depends(get_optional_auth_header)],
) -> SOConfirmResponse:
    return service.confirm_sales_order(payload, auth_header=auth_header)


@router.post("/conversions/bom/draft", response_model=BOMConvertResponse)
def convert_bom_draft(
    payload: BOMConvertRequest,
    service: Annotated[ConversionService, Depends(get_conversion_service)],
    auth_header: Annotated[str | None, Depends(get_optional_auth_header)],
) -> BOMConvertResponse:
    return service.draft_bom(payload, auth_header=auth_header)


@router.post("/conversions/bom/confirm", response_model=BOMConfirmResponse)
def confirm_bom_write(
    payload: BOMConfirmRequest,
    service: Annotated[ConversionService, Depends(get_conversion_service)],
    auth_header: Annotated[str | None, Depends(get_optional_auth_header)],
) -> BOMConfirmResponse:
    return service.confirm_bom(payload, auth_header=auth_header)


@router.post("/conversions/pricing/draft", response_model=PricingConvertResponse)
async def convert_pricing_draft(
    tracker_name: Annotated[str, Form(...)],
    service: Annotated[ConversionService, Depends(get_conversion_service)],
    auth_header: Annotated[str | None, Depends(get_optional_auth_header)],
    raw_text: Annotated[str, Form()] = "",
    provider_mode: Annotated[RequestedProviderMode, Form()] = "default",
    allow_fallback: Annotated[bool, Form()] = True,
    file: Annotated[UploadFile | None, File()] = None,
) -> PricingConvertResponse:
    file_bytes = await file.read() if file is not None else None
    filename = file.filename if file is not None else None
    parsed = parse_unstructured_input(
        raw_text=raw_text,
        filename=filename,
        file_bytes=file_bytes,
    )
    return service.draft_pricing(
        tracker_name.strip(),
        parsed,
        provider_mode=provider_mode,
        allow_fallback=allow_fallback,
        auth_header=auth_header,
    )


@router.post("/conversions/pricing/confirm", response_model=PricingConfirmResponse)
def confirm_pricing_write(
    payload: PricingConfirmRequest,
    service: Annotated[ConversionService, Depends(get_conversion_service)],
    auth_header: Annotated[str | None, Depends(get_optional_auth_header)],
) -> PricingConfirmResponse:
    return service.confirm_pricing(payload, auth_header=auth_header)


@router.get("/audit/metrics", response_model=list[AuditMetricEntry])
def list_audit_metrics(
    audit_logger: Annotated[AuditLogger, Depends(get_audit_logger)],
    limit: int = 50,
) -> list[AuditMetricEntry]:
    return audit_logger.list_recent(limit=limit)
