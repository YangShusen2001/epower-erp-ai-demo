from __future__ import annotations

from typing import Any

import frappe
from frappe import _

from epower_erp.controllers.common import get_tracker_or_throw
from epower_erp.rules.rbac import can_access_tracker_view, strip_sensitive_purchasing_fields
from epower_erp.rules.so_tracking import build_tracker_view_payload

TRACKER_FIELDS: tuple[str, ...] = (
    "name",
    "sales_order",
    "sales_order_item",
    "so_item_idx",
    "customer",
    "item_code",
    "item_name",
    "qty",
    "uom",
    "stock_qty",
    "stock_uom",
    "conversion_factor",
    "delivery_date",
    "current_stage",
    "blocking_reason",
    "current_owner_roles",
    "stage_entered_at",
    "spec_confirm_status",
    "spec_confirmed_by",
    "spec_confirmed_at",
    "spec_confirm_remark",
    "sample_confirm_status",
    "sample_confirmed_by",
    "sample_confirmed_at",
    "sample_confirm_remark",
    "material_release_status",
    "material_released_by",
    "material_released_at",
    "material_release_reject_reason",
    "active_bom",
    "bom_review_status",
    "material_request",
    "pricing_status",
    "linked_purchase_orders",
)

HISTORY_FIELDS: tuple[str, ...] = (
    "event_time",
    "event_type",
    "from_stage",
    "to_stage",
    "actor",
    "actor_role",
    "note",
)


def _row_to_history_dict(row: Any) -> dict[str, Any]:
    return {field: row.get(field) for field in HISTORY_FIELDS}


def _require_tracker_access() -> tuple[str, list[str]]:
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_access_tracker_view(roles, user=user):
        frappe.throw(_("无权访问销售订单行追踪视图"), frappe.PermissionError)
    return user, roles


def _fetch_history_rows(tracker_names: list[str]) -> dict[str, list[dict[str, Any]]]:
    if not tracker_names:
        return {}
    rows = frappe.get_all(
        "SO Line Tracker History",
        filters={"parent": ["in", tracker_names], "parenttype": "SO Line Tracker"},
        fields=["parent", *HISTORY_FIELDS],
        order_by="event_time asc, idx asc",
    )
    grouped: dict[str, list[dict[str, Any]]] = {name: [] for name in tracker_names}
    for row in rows:
        grouped.setdefault(row["parent"], []).append(_row_to_history_dict(row))
    return grouped


@frappe.whitelist()
def list_so_line_trackers(
    sales_order: str | None = None,
    current_stage: str | None = None,
    customer: str | None = None,
) -> list[dict[str, Any]]:
    """Return tracked SO lines with stage, parallel statuses, blocker, linked docs, and history."""
    user, roles = _require_tracker_access()

    filters: dict[str, Any] = {}
    if sales_order:
        filters["sales_order"] = sales_order
    if current_stage:
        filters["current_stage"] = current_stage
    if customer:
        filters["customer"] = customer

    trackers = frappe.get_all(
        "SO Line Tracker",
        filters=filters,
        fields=list(TRACKER_FIELDS),
        order_by="delivery_date asc, sales_order asc, so_item_idx asc",
    )
    history_by_tracker = _fetch_history_rows([t["name"] for t in trackers])

    return [
        build_tracker_view_payload(
            tracker=tracker,
            history_rows=history_by_tracker.get(tracker["name"], []),
            roles=roles,
            user=user,
        )
        for tracker in trackers
    ]


@frappe.whitelist()
def get_so_line_tracker_detail(tracker_name: str) -> dict[str, Any]:
    """Return full tracking details for a single SO Line Tracker record."""
    user, roles = _require_tracker_access()
    tracker_doc = get_tracker_or_throw(tracker_name)
    tracker_dict = {field: tracker_doc.get(field) for field in TRACKER_FIELDS}
    history_rows = [_row_to_history_dict(row) for row in (tracker_doc.get("history") or [])]
    payload = build_tracker_view_payload(
        tracker=tracker_dict,
        history_rows=history_rows,
        roles=roles,
        user=user,
    )
    payload["attachments"] = frappe.get_all(
        "File",
        filters={"attached_to_doctype": "SO Line Tracker", "attached_to_name": tracker_name},
        fields=["name", "file_name", "file_url", "owner", "creation"],
        order_by="creation asc",
    )
    payload["bom_review_logs"] = [
        {
            "bom_name": row.get("bom_name"),
            "revision_no": row.get("revision_no"),
            "action": row.get("action"),
            "actor": row.get("actor"),
            "action_time": row.get("action_time"),
            "reason_or_note": row.get("reason_or_note"),
            "diff_summary": row.get("diff_summary"),
        }
        for row in (tracker_doc.get("bom_review_logs") or [])
    ]
    active_bom_name = payload["linked_documents"].get("bom")
    payload["active_bom_info"] = (
        frappe.db.get_value(
            "BOM",
            active_bom_name,
            [
                "name",
                "docstatus",
                "epower_revision_no",
                "epower_bom_review_status",
                "epower_revision_note",
                "epower_previous_bom",
                "epower_reject_reason",
                "quantity",
                "uom",
                "owner",
            ],
            as_dict=True,
        )
        if active_bom_name and frappe.db.exists("BOM", active_bom_name)
        else None
    )
    return strip_sensitive_purchasing_fields(payload, roles=roles, user=user)
