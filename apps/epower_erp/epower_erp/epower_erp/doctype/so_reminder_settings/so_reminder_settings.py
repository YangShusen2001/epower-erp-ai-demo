from __future__ import annotations

from typing import Any

import frappe
from epower_erp.rules.reminders import ReminderConfig, validate_reminder_config
from frappe import _
from frappe.model.document import Document


def settings_doc_to_config(doc: Any) -> ReminderConfig:
    """Build and validate a ReminderConfig from an SO Reminder Settings document."""
    cfg = ReminderConfig(
        outbound_enabled=bool(doc.get("outbound_enabled")),
        remind_interval_minutes=int(doc.get("remind_interval_minutes") or 30),
        escalation_threshold_minutes=int(doc.get("escalation_threshold_minutes") or 240),
        work_hours_enabled=(
            True if doc.get("work_hours_enabled") is None else bool(doc.get("work_hours_enabled"))
        ),
        work_start_time=str(doc.get("work_start_time") or "09:00"),
        work_end_time=str(doc.get("work_end_time") or "18:30"),
        max_retries=int(doc.get("max_retries") if doc.get("max_retries") is not None else 2),
        smtp_enabled=True if doc.get("smtp_enabled") is None else bool(doc.get("smtp_enabled")),
        wecom_enabled=True if doc.get("wecom_enabled") is None else bool(doc.get("wecom_enabled")),
    )
    return validate_reminder_config(cfg)


class SOReminderSettings(Document):
    """Singleton configuration for per-SO-line independent reminder scheduling."""

    def validate(self) -> None:
        try:
            settings_doc_to_config(self)
        except ValueError as exc:
            frappe.throw(_(str(exc)), frappe.ValidationError)
