from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from epower_erp.notifications.base import DeliveryResult, execute_with_retry_and_dedup
from epower_erp.rules.reminders import (
    CHANNEL_SMTP,
    CHANNEL_WECOM,
    ReminderMessage,
    render_smtp_email,
    render_wecom_payload,
)


@dataclass(frozen=True)
class RecordedDispatch:
    """Captured notification payload stored by InMemoryRecorderChannel during tests."""

    channel: str
    targets: tuple[str, ...]
    message: ReminderMessage
    rendered: dict[str, Any]


class InMemoryRecorderChannel:
    """In-memory test double for NotificationChannel capturing rendered payloads without I/O."""

    def __init__(self, *, channel_name: str = CHANNEL_SMTP, fail_attempts: int = 0) -> None:
        self.channel_name = channel_name
        self._remaining_failures = max(0, int(fail_attempts))
        self.sent_dedup_keys: set[str] = set()
        self.sent_records: list[RecordedDispatch] = []

    def send(
        self,
        *,
        targets: Sequence[str],
        message: ReminderMessage,
        max_retries: int = 2,
    ) -> DeliveryResult:
        cleaned_targets = tuple(t.strip() for t in targets if t.strip())
        if self.channel_name == CHANNEL_WECOM:
            rendered: dict[str, Any] = render_wecom_payload(message)
            summary = str(rendered["markdown"]["content"])
        else:
            email = render_smtp_email(message)
            rendered = {
                "subject": email.subject,
                "plain_text": email.plain_text,
                "html_body": email.html_body,
            }
            summary = email.subject

        def _attempt() -> None:
            if self._remaining_failures > 0:
                self._remaining_failures -= 1
                raise RuntimeError(f"{self.channel_name} simulated transient failure")
            self.sent_records.append(
                RecordedDispatch(
                    channel=self.channel_name,
                    targets=cleaned_targets,
                    message=message,
                    rendered=rendered,
                )
            )

        return execute_with_retry_and_dedup(
            channel_name=self.channel_name,
            targets=cleaned_targets,
            dedup_key=message.dedup_key,
            sent_dedup_keys=self.sent_dedup_keys,
            max_retries=max_retries,
            summary=summary,
            attempt_fn=_attempt,
        )
