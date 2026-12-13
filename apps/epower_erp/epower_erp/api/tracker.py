from __future__ import annotations

from typing import Any

import frappe
from frappe import _

from epower_erp.rules.rbac import can_access_tracker_view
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
        fields=[
            "parent",
            "event_time",
            "event_type",
            "from_stage",
            "to_stage",
            "actor",
            "actor_role",
            "note",
        ],
        order_by="event_time asc, idx asc",
    )
    grouped: dict[str, list[dict[str, Any]]] = {name: [] for name in tracker_names}
    for row in rows:
        grouped.setdefault(row["parent"], []).append(dict(row))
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
    if not frappe.db.exists("SO Line Tracker", tracker_name):
        frappe.throw(
            _("未找到销售订单行追踪记录: {0}").format(tracker_name),
            frappe.DoesNotExistError,
        )

    tracker_doc = frappe.get_doc("SO Line Tracker", tracker_name)
    tracker_dict = {field: tracker_doc.get(field) for field in TRACKER_FIELDS}
    history_rows = [
        {
            "event_time": row.get("event_time"),
            "event_type": row.get("event_type"),
            "from_stage": row.get("from_stage"),
            "to_stage": row.get("to_stage"),
            "actor": row.get("actor"),
            "actor_role": row.get("actor_role"),
            "note": row.get("note"),
        }
        for row in (tracker_doc.get("history") or [])
    ]
    return build_tracker_view_payload(
        tracker=tracker_dict,
        history_rows=history_rows,
        roles=roles,
        user=user,
    )
