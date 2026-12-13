from __future__ import annotations

from typing import Any

import frappe
from frappe import _

from epower_erp.controllers.common import get_tracker_or_throw
from epower_erp.controllers.reminders import scan_and_dispatch_due_reminders
from epower_erp.rules.rbac import (
    ADMIN_ROLES,
    can_access_tracker_view,
    has_any_role,
    strip_sensitive_purchasing_fields,
)

TIMER_FIELDS: tuple[str, ...] = (
    "name",
    "so_line_tracker",
    "sales_order",
    "so_item_idx",
    "item_code",
    "node_key",
    "node_label",
    "owner_role",
    "entered_at",
    "next_remind_at",
    "last_reminded_at",
    "remind_count",
    "is_escalated",
    "escalated_at",
    "is_active",
    "closed_at",
    "close_reason",
)

LOG_FIELDS: tuple[str, ...] = (
    "name",
    "timer",
    "so_line_tracker",
    "sales_order",
    "node_label",
    "owner_role",
    "log_type",
    "channel",
    "target",
    "delivery_status",
    "sent_at",
    "retry_count",
    "dedup_key",
    "summary",
    "error_message",
)


def _require_tracker_access() -> tuple[str, list[str]]:
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_access_tracker_view(roles, user=user):
        frappe.throw(_("无权查看单单催办计时与记录"), frappe.PermissionError)
    return user, roles


@frappe.whitelist()
def get_reminder_status_for_tracker(tracker_name: str) -> dict[str, Any]:
    """Return active/historical timers and delivery audit logs for a single SO Line Tracker."""
    user, roles = _require_tracker_access()
    tracker = get_tracker_or_throw(tracker_name)

    timers = frappe.get_all(
        "SO Reminder Timer",
        filters={"so_line_tracker": tracker.name},
        fields=list(TIMER_FIELDS),
        order_by="is_active desc, entered_at desc",
    )
    logs = frappe.get_all(
        "SO Reminder Log",
        filters={"so_line_tracker": tracker.name},
        fields=list(LOG_FIELDS),
        order_by="sent_at desc, creation desc",
        limit_page_length=50,
    )
    payload: dict[str, Any] = {
        "tracker": tracker.name,
        "sales_order": tracker.sales_order,
        "timers": timers,
        "logs": logs,
    }
    return strip_sensitive_purchasing_fields(payload, roles=roles, user=user)


@frappe.whitelist()
def list_reminder_logs(
    sales_order: str | None = None,
    tracker_name: str | None = None,
    log_type: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return filtered reminder delivery audit logs with price redaction."""
    user, roles = _require_tracker_access()
    filters: dict[str, Any] = {}
    if sales_order:
        filters["sales_order"] = sales_order
    if tracker_name:
        filters["so_line_tracker"] = tracker_name
    if log_type:
        filters["log_type"] = log_type

    page_len = max(1, min(int(limit or 50), 200))
    rows = frappe.get_all(
        "SO Reminder Log",
        filters=filters,
        fields=list(LOG_FIELDS),
        order_by="sent_at desc, creation desc",
        limit_page_length=page_len,
    )
    return [strip_sensitive_purchasing_fields(row, roles=roles, user=user) for row in rows]


@frappe.whitelist()
def trigger_reminder_scan_now() -> dict[str, Any]:
    """Manually trigger one reminder scan cycle (System Manager / Administrator only)."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not has_any_role(roles, ADMIN_ROLES, user=user):
        frappe.throw(_("仅系统管理员可手动触发催办巡检"), frappe.PermissionError)
    try:
        return scan_and_dispatch_due_reminders()
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)
        raise
