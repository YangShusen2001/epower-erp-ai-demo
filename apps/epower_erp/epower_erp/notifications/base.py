from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from epower_erp.rules.reminders import ReminderMessage


@dataclass(frozen=True)
class DeliveryResult:
    """Outcome of attempting to deliver one reminder message through a channel."""

    channel: str
    target: str
    success: bool
    retry_count: int = 0
    deduplicated: bool = False
    summary: str = ""
    error_message: str = ""


class NotificationChannel(Protocol):
    """Pluggable outbound notification channel protocol."""

    channel_name: str

    def send(
        self,
        *,
        targets: Sequence[str],
        message: ReminderMessage,
        max_retries: int = 2,
    ) -> DeliveryResult:
        """Deliver a single reminder message to one or more channel targets."""
        ...


def execute_with_retry_and_dedup(
    *,
    channel_name: str,
    targets: Sequence[str],
    dedup_key: str,
    sent_dedup_keys: set[str],
    max_retries: int,
    summary: str,
    attempt_fn: Callable[[], None],
) -> DeliveryResult:
    """Shared retry + per-channel deduplication helper for NotificationChannel adapters."""
    target_label = ", ".join(targets)
    if dedup_key and dedup_key in sent_dedup_keys:
        return DeliveryResult(
            channel=channel_name,
            target=target_label,
            success=True,
            retry_count=0,
            deduplicated=True,
            summary=summary,
        )

    retries = max(0, int(max_retries))
    last_err = ""
    for attempt in range(retries + 1):
        try:
            attempt_fn()
        except Exception as exc:
            last_err = str(exc)
            continue
        if dedup_key:
            sent_dedup_keys.add(dedup_key)
        return DeliveryResult(
            channel=channel_name,
            target=target_label,
            success=True,
            retry_count=attempt,
            deduplicated=False,
            summary=summary,
        )

    return DeliveryResult(
        channel=channel_name,
        target=target_label,
        success=False,
        retry_count=retries,
        deduplicated=False,
        summary=summary,
        error_message=last_err,
    )
