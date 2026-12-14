from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from ai_service.interfaces.knowledge import KnowledgeChunkHit
from ai_service.interfaces.llm import RequestedProviderMode
from ai_service.interfaces.tools import ToolCallTrace
from ai_service.schemas.common import PrivacyNotice


class ReadOnlyToolInfo(BaseModel):
    name: str
    description: str
    read_only: Literal[True] = True


class TrackingQueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    tracker_name: str | None = None
    sales_order: str | None = None
    include_reminder_draft: bool = True
    top_k: int = Field(default=3, ge=1, le=8)
    provider_mode: RequestedProviderMode = "default"


class SingleOrderDiagnoseRequest(BaseModel):
    question: str = Field(
        default=(
            "请深度诊断该销售订单行的当前阻塞根因、历史退回/驳回情况、"
            "净缺口/缺价及催办状态，并起草可复制中文催办文案。"
        ),
        min_length=1,
        max_length=2000,
    )
    include_reminder_draft: bool = True
    top_k: int = Field(default=3, ge=1, le=8)
    provider_mode: RequestedProviderMode = "default"


class ERPFactRecord(BaseModel):
    tracker_name: str
    sales_order: str
    customer: str
    item_code: str
    item_name: str
    qty: float
    uom: str = "Nos"
    delivery_date: str = ""
    required_date: str = ""
    days_to_delivery: int | None = None
    days_to_required_date: int | None = None
    current_stage: str
    current_owner_roles: str = ""
    blocking_reason: str = ""
    waiting_minutes: int = 0
    spec_confirm_status: str = ""
    sample_confirm_status: str = ""
    material_release_status: str = ""
    active_bom: str = ""
    bom_review_status: str = ""
    bom_reject_count: int = 0
    release_return_count: int = 0
    material_request: str = ""
    pricing_status: str = ""
    missing_price_count: int = 0
    linked_purchase_orders: list[str] = Field(default_factory=list)
    remind_count: int = 0
    is_escalated: bool = False
    fact_verified: bool = True
    verified_at: str = ""


class RecommendedOrderItem(BaseModel):
    tracker_name: str
    sales_order: str
    item_code: str
    item_name: str
    priority_rank: int = Field(ge=1)
    current_stage: str
    root_cause: str
    recommended_action: str
    rag_source_ids: list[str] = Field(default_factory=list)


class DeferredOrderItem(BaseModel):
    tracker_name: str
    sales_order: str
    item_code: str
    item_name: str
    current_stage: str
    defer_reason: str


class TrackingAIAnalysis(BaseModel):
    summary: str
    recommended_items: list[RecommendedOrderItem] = Field(default_factory=list)
    deferred_items: list[DeferredOrderItem] = Field(default_factory=list)
    rag_used: bool = False
    rag_citations: list[KnowledgeChunkHit] = Field(default_factory=list)


class CopyableReminderDraft(BaseModel):
    tracker_name: str
    sales_order: str
    target_role: str
    subject: str
    message: str
    auto_send_allowed: Literal[False] = False
    disclaimer: str = "仅供人工复制或核对，系统绝不代替单单催办引擎自动外发"


class TrackingMeta(BaseModel):
    provider: str
    model: str
    is_local: bool
    latency_ms: int = Field(ge=0)
    validation_passed: bool
    fallback_used: bool
    fallback_badge: str = ""
    fallback_reason: str = ""
    rounds_used: int = Field(ge=0)
    tool_calls_count: int = Field(ge=0)
    privacy_scrubbed: Literal[True] = True
    privacy_notice: PrivacyNotice


class TrackingAnalysisResponse(BaseModel):
    question: str
    focus_tracker: str | None = None
    erp_facts: list[ERPFactRecord] = Field(default_factory=list)
    ai_analysis: TrackingAIAnalysis
    reminder_drafts: list[CopyableReminderDraft] = Field(default_factory=list)
    tool_traces: list[ToolCallTrace] = Field(default_factory=list)
    meta: TrackingMeta
