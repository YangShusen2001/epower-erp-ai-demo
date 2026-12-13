from __future__ import annotations

from epower_erp.notifications.base import DeliveryResult, NotificationChannel
from epower_erp.notifications.recorder import InMemoryRecorderChannel, RecordedDispatch
from epower_erp.notifications.smtp import SMTPNotificationChannel
from epower_erp.notifications.wecom import WeComWebhookChannel

__all__ = [
    "DeliveryResult",
    "InMemoryRecorderChannel",
    "NotificationChannel",
    "RecordedDispatch",
    "SMTPNotificationChannel",
    "WeComWebhookChannel",
]
