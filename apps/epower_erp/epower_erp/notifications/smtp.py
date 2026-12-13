from __future__ import annotations

from collections.abc import Sequence

from epower_erp.notifications.base import DeliveryResult, execute_with_retry_and_dedup
from epower_erp.rules.reminders import CHANNEL_SMTP, ReminderMessage, render_smtp_email


class SMTPNotificationChannel:
    """Production SMTP email adapter backed by Frappe's sendmail."""

    channel_name: str = CHANNEL_SMTP

    def __init__(self) -> None:
        self.sent_dedup_keys: set[str] = set()

    def send(
        self,
        *,
        targets: Sequence[str],
        message: ReminderMessage,
        max_retries: int = 2,
    ) -> DeliveryResult:
        recipients = [addr.strip() for addr in targets if addr.strip()]
        if not recipients:
            return DeliveryResult(
                channel=self.channel_name,
                target="",
                success=False,
                error_message="未配置有效的 SMTP 收件邮箱",
            )
        rendered = render_smtp_email(message)

        def _dispatch() -> None:
            import frappe

            frappe.sendmail(
                recipients=recipients,
                subject=rendered.subject,
                message=rendered.html_body,
                content=rendered.plain_text,
                now=True,
            )

        return execute_with_retry_and_dedup(
            channel_name=self.channel_name,
            targets=recipients,
            dedup_key=message.dedup_key,
            sent_dedup_keys=self.sent_dedup_keys,
            max_retries=max_retries,
            summary=rendered.subject,
            attempt_fn=_dispatch,
        )
