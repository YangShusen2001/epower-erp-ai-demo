from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

from ai_service.interfaces.knowledge import KnowledgeChunkHit
from ai_service.interfaces.llm import RequestedProviderMode
from ai_service.schemas.common import ConversionMeta


def _validate_iso_date(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    date.fromisoformat(cleaned)
    return cleaned


class SODraftLine(BaseModel):
    item_code: str = Field(min_length=1)
    item_name: str = ""
    qty: float = Field(gt=0)
    uom: str = "Nos"
    delivery_date: str | None = None
    rate: float | None = Field(default=None, ge=0)
    matched_in_erp: bool = False
    notes: str = ""

    @field_validator("item_code")
    @classmethod
    def _strip_item_code(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("物料编码不能为空")
        return cleaned

    @field_validator("delivery_date")
    @classmethod
    def _check_line_date(cls, v: str | None) -> str | None:
        return _validate_iso_date(v)


class SODraft(BaseModel):
    draft_id: str = Field(default_factory=lambda: str(uuid4()))
    customer: str = ""
    customer_matched_in_erp: bool = False
    delivery_date: str | None = None
    remarks: str = ""
    items: list[SODraftLine] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @field_validator("delivery_date")
    @classmethod
    def _check_order_date(cls, v: str | None) -> str | None:
        return _validate_iso_date(v)


class SOConvertResponse(BaseModel):
    draft: SODraft
    meta: ConversionMeta
    source_summary: str


class SOConfirmLine(BaseModel):
    item_code: str = Field(min_length=1)
    qty: float = Field(gt=0)
    delivery_date: str | None = None
    rate: float | None = Field(default=None, ge=0)
    uom: str | None = None

    @field_validator("item_code")
    @classmethod
    def _clean_item_code(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("成品编码不能为空")
        return cleaned

    @field_validator("delivery_date")
    @classmethod
    def _check_date(cls, v: str | None) -> str | None:
        return _validate_iso_date(v)


class SOConfirmRequest(BaseModel):
    draft_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    customer: str = Field(min_length=1)
    delivery_date: str = Field(min_length=10)
    company: str | None = None
    items: list[SOConfirmLine] = Field(min_length=1)
    submit: bool = True

    @field_validator("customer")
    @classmethod
    def _clean_customer(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("客户名称不能为空")
        return cleaned

    @field_validator("delivery_date")
    @classmethod
    def _check_delivery(cls, v: str) -> str:
        parsed = _validate_iso_date(v)
        assert parsed is not None
        return parsed


class SOConfirmResponse(BaseModel):
    confirmed: Literal[True] = True
    sales_order: str
    docstatus: int
    customer: str
    delivery_date: str
    trackers: list[str] = Field(default_factory=list)


class BOMConvertRequest(BaseModel):
    tracker_name: str | None = None
    finished_item_code: str = ""
    process_description: str = Field(min_length=1)
    provider_mode: RequestedProviderMode = "default"
    top_k: int = Field(default=4, ge=1, le=10)
    allow_fallback: bool = True

    @field_validator("process_description")
    @classmethod
    def _clean_desc(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("工艺描述不能为空")
        return cleaned


class BOMDraftLine(BaseModel):
    item_code: str = Field(min_length=1)
    item_name: str = ""
    qty: float = Field(gt=0)
    uom: str = "Nos"
    matched_in_erp: bool = False
    source_citation: str = ""
    rationale: str = ""

    @field_validator("item_code")
    @classmethod
    def _clean_item_code(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("子物料编码不能为空")
        return cleaned


class BOMDraft(BaseModel):
    draft_id: str = Field(default_factory=lambda: str(uuid4()))
    tracker_name: str = ""
    finished_item_code: str = ""
    items: list[BOMDraftLine] = Field(default_factory=list)
    engineering_notes: str = ""
    missing_fields: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class BOMConvertResponse(BaseModel):
    draft: BOMDraft
    rag_citations: list[KnowledgeChunkHit] = Field(default_factory=list)
    meta: ConversionMeta


class BOMConfirmLine(BaseModel):
    item_code: str = Field(min_length=1)
    qty: float = Field(gt=0)
    uom: str | None = None

    @field_validator("item_code")
    @classmethod
    def _clean_item(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("子物料编码不能为空")
        return cleaned


class BOMConfirmRequest(BaseModel):
    finished_item_code: str = Field(min_length=1)
    draft_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    tracker_name: str = Field(min_length=1)
    items: list[BOMConfirmLine] = Field(min_length=1)

    @field_validator("tracker_name")
    @classmethod
    def _clean_tracker(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("关联销售订单行追踪 ID 不能为空")
        return cleaned


class BOMConfirmResponse(BaseModel):
    confirmed: Literal[True] = True
    bom_name: str
    tracker: str
    revision_no: int
    review_status: str


DeviationLevel = Literal["normal", "warning", "high", "no_history"]


class PricingDraftLine(BaseModel):
    material_request_item: str = ""
    item_code: str = Field(min_length=1)
    item_name: str = ""
    pr_qty: float = Field(default=0.0, ge=0)
    uom: str = "Nos"
    supplier: str = ""
    supplier_matched_in_erp: bool = False
    unit_price: float = Field(gt=0)
    currency: str = ""
    matched_pr_line: bool = False
    historical_latest_price: float | None = None
    historical_avg_price: float | None = None
    deviation_pct: float | None = None
    deviation_level: DeviationLevel = "no_history"
    deviation_note: str = ""
    notes: str = ""

    @field_validator("item_code")
    @classmethod
    def _clean_item_code(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("物料编码不能为空")
        return cleaned


class PricingDraft(BaseModel):
    draft_id: str = Field(default_factory=lambda: str(uuid4()))
    target_currency: str = ""
    tracker_name: str
    material_request: str = ""
    items: list[PricingDraftLine] = Field(default_factory=list)
    unmatched_pr_items: list[str] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PricingConvertResponse(BaseModel):
    draft: PricingDraft
    meta: ConversionMeta
    source_summary: str


class PricingConfirmLine(BaseModel):
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    material_request_item: str | None = None
    item_code: str = Field(min_length=1)
    supplier: str = Field(min_length=1)
    unit_price: float = Field(gt=0)

    @field_validator("item_code", "supplier")
    @classmethod
    def _clean_required(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("物料编码与供应商均不能为空")
        return cleaned


class PricingConfirmRequest(BaseModel):
    draft_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    tracker_name: str = Field(min_length=1)
    items: list[PricingConfirmLine] = Field(min_length=1)

    @field_validator("tracker_name")
    @classmethod
    def _clean_tracker(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("关联销售订单行追踪 ID 不能为空")
        return cleaned


class PricingConfirmResponse(BaseModel):
    confirmed: Literal[True] = True
    tracker: str
    material_request: str
    current_stage: str
    pricing_status: str
    is_ready: bool
    missing_count: int
    blocking_reason: str = ""
