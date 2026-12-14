from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class PrivacyNotice(BaseModel):
    provider: str
    model: str
    is_local: bool
    message: str
    supports_ollama_switch: bool = True


class ConversionMeta(BaseModel):
    provider: str
    model: str
    is_local: bool
    latency_ms: int = Field(ge=0)
    validation_passed: bool
    fallback_used: bool
    requires_human_confirmation: Literal[True] = True
    privacy_notice: PrivacyNotice


class AuditMetricEntry(BaseModel):
    timestamp: str
    endpoint: str
    provider: str
    model: str
    latency_ms: int = Field(ge=0)
    validation_passed: bool
    fallback_used: bool
    confirmed_write: bool = False
    rag_hit_count: int = Field(default=0, ge=0)
    tool_calls: list[str] = Field(default_factory=list)
    input_kind: str = ""
    status: str = "ok"
    error_code: str = ""
