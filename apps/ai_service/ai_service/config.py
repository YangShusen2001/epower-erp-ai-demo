from __future__ import annotations

import os
from typing import Literal

from pydantic import BaseModel, Field

ProviderMode = Literal["openai_compatible", "ollama"]


def _parse_csv_env(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


class AISettings(BaseModel):
    """Runtime configuration loaded from environment variables for the AI sidecar."""

    erpnext_base_url: str = "http://erpnext:8000"
    erpnext_site_name: str = "erp.localhost"
    erpnext_api_key: str = ""
    erpnext_api_secret: str = ""
    erpnext_timeout_seconds: float = Field(default=15.0, gt=0)

    llm_provider: ProviderMode = "openai_compatible"
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_api_key: str = ""
    llm_timeout_seconds: float = Field(default=30.0, gt=0)

    ollama_base_url: str = "http://host.docker.internal:11434/v1"
    ollama_model: str = "qwen2.5:7b"

    rag_persist_dir: str = "./data/rag"
    audit_log_path: str = "./data/audit/ai_metrics.jsonl"
    cors_allow_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )

    @classmethod
    def from_env(cls) -> AISettings:
        raw_provider = os.environ.get("LLM_PROVIDER", "openai_compatible").strip().lower()
        provider: ProviderMode = "ollama" if raw_provider == "ollama" else "openai_compatible"

        raw_timeout = os.environ.get("LLM_TIMEOUT_SECONDS", "30").strip()
        try:
            llm_timeout = max(1.0, float(raw_timeout))
        except ValueError:
            llm_timeout = 30.0

        raw_erp_timeout = os.environ.get("ERPNEXT_TIMEOUT_SECONDS", "15").strip()
        try:
            erp_timeout = max(1.0, float(raw_erp_timeout))
        except ValueError:
            erp_timeout = 15.0

        raw_origins = os.environ.get(
            "AI_CORS_ALLOW_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
        )
        origins = _parse_csv_env(raw_origins) or ["http://localhost:3000", "http://127.0.0.1:3000"]

        return cls(
            erpnext_base_url=os.environ.get("ERPNEXT_BASE_URL", "http://erpnext:8000").strip()
            or "http://erpnext:8000",
            erpnext_site_name=os.environ.get("ERPNEXT_SITE_NAME", "erp.localhost").strip()
            or "erp.localhost",
            erpnext_api_key=os.environ.get("ERPNEXT_API_KEY", "").strip(),
            erpnext_api_secret=os.environ.get("ERPNEXT_API_SECRET", "").strip(),
            erpnext_timeout_seconds=erp_timeout,
            llm_provider=provider,
            llm_base_url=os.environ.get("LLM_BASE_URL", "https://api.deepseek.com/v1").strip()
            or "https://api.deepseek.com/v1",
            llm_model=os.environ.get("LLM_MODEL", "deepseek-chat").strip() or "deepseek-chat",
            llm_api_key=os.environ.get("LLM_API_KEY", "").strip(),
            llm_timeout_seconds=llm_timeout,
            ollama_base_url=os.environ.get(
                "OLLAMA_BASE_URL", "http://host.docker.internal:11434/v1"
            ).strip()
            or "http://host.docker.internal:11434/v1",
            ollama_model=os.environ.get("OLLAMA_MODEL", "qwen2.5:7b").strip() or "qwen2.5:7b",
            rag_persist_dir=os.environ.get("RAG_PERSIST_DIR", "./data/rag").strip()
            or "./data/rag",
            audit_log_path=os.environ.get(
                "AI_AUDIT_LOG_PATH", "./data/audit/ai_metrics.jsonl"
            ).strip()
            or "./data/audit/ai_metrics.jsonl",
            cors_allow_origins=origins,
        )
