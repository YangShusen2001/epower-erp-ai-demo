from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Any

import frappe
from frappe import _

from epower_erp.rules.rbac import BUSINESS_ROLES
from epower_erp.rules.so_tracking import HistoryEntrySpec


def resolve_actor_role(user: str, preferred_role: str | None = None) -> str:
    """Resolve the actor's primary canonical business role (or admin role)."""
    roles = frappe.get_roles(user)
    if preferred_role and preferred_role in roles:
        return preferred_role
    for role in BUSINESS_ROLES:
        if role in roles:
            return role
    if "System Manager" in roles:
        return "System Manager"
    return "Administrator"


def get_tracker_or_throw(tracker_name: str) -> Any:
    """Fetch SO Line Tracker document or throw DoesNotExistError."""
    if not frappe.db.exists("SO Line Tracker", tracker_name):
        frappe.throw(
            _("未找到销售订单行追踪记录: {0}").format(tracker_name),
            frappe.DoesNotExistError,
        )
    return frappe.get_doc("SO Line Tracker", tracker_name)


def apply_tracker_transition(
    tracker: Any,
    updates: dict[str, Any],
    history: HistoryEntrySpec,
) -> None:
    """Apply state updates and append a history row to an SO Line Tracker document."""
    for fieldname, value in updates.items():
        tracker.set(fieldname, value)
    tracker.append("history", asdict(history))


def append_bom_review_log(
    tracker: Any,
    *,
    bom_name: str,
    revision_no: int,
    action: str,
    actor: str,
    action_time: datetime,
    reason_or_note: str,
    diff_summary: str,
    items_snapshot_json: str,
) -> None:
    """Append a structured BOM review log row onto an SO Line Tracker."""
    tracker.append(
        "bom_review_logs",
        {
            "bom_name": bom_name,
            "revision_no": revision_no,
            "action": action,
            "actor": actor,
            "action_time": action_time,
            "reason_or_note": reason_or_note,
            "diff_summary": diff_summary,
            "items_snapshot_json": items_snapshot_json,
        },
    )


def publish_tracker_update(tracker_name: str) -> None:
    """Broadcast real-time tracker update event so open R&D views refresh."""
    frappe.publish_realtime(
        "epower_tracker_updated",
        {"tracker": tracker_name},
        after_commit=True,
    )
