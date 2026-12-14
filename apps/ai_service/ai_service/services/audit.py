from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from ai_service.schemas.common import AuditMetricEntry


class AuditLogger:
    """Sanitized AI call metrics logger.

    Never stores raw prompts, customer emails, supplier quotes, unit prices, or API keys.
    """

    def __init__(self, log_path: str | Path | None = "./data/audit/ai_metrics.jsonl") -> None:
        self._path: Path | None = Path(log_path) if log_path else None
        self._memory_entries: list[AuditMetricEntry] = []
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        *,
        endpoint: str,
        provider: str,
        model: str,
        latency_ms: int,
        validation_passed: bool,
        fallback_used: bool,
        confirmed_write: bool = False,
        rag_hit_count: int = 0,
        tool_calls: list[str] | None = None,
        input_kind: str = "",
        status: str = "ok",
        error_code: str = "",
    ) -> AuditMetricEntry:
        entry = AuditMetricEntry(
            timestamp=datetime.now(UTC).isoformat(),
            endpoint=endpoint,
            provider=provider,
            model=model,
            latency_ms=max(0, latency_ms),
            validation_passed=validation_passed,
            fallback_used=fallback_used,
            confirmed_write=confirmed_write,
            rag_hit_count=max(0, rag_hit_count),
            tool_calls=list(tool_calls or []),
            input_kind=input_kind,
            status=status,
            error_code=error_code,
        )
        self._memory_entries.append(entry)
        if len(self._memory_entries) > 500:
            self._memory_entries = self._memory_entries[-500:]
        if self._path is not None:
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(entry.model_dump_json() + "\n")
        return entry

    def list_recent(self, *, limit: int = 50) -> list[AuditMetricEntry]:
        capped = max(1, min(limit, 200))
        if self._path is not None and self._path.is_file():
            lines = self._path.read_text(encoding="utf-8").splitlines()
            parsed: list[AuditMetricEntry] = []
            for line in lines[-capped:]:
                if not line.strip():
                    continue
                try:
                    parsed.append(AuditMetricEntry.model_validate(json.loads(line)))
                except Exception:
                    continue
            return list(reversed(parsed))
        return list(reversed(self._memory_entries[-capped:]))
