from __future__ import annotations

from typing import Any

import frappe
from frappe import _

from epower_erp.api.tracker import list_so_line_trackers
from epower_erp.rules.rbac import can_access_tracker_view


def get_columns() -> list[dict[str, Any]]:
    """Return Chinese report columns for SO Line Tracking Overview."""
    return [
        {
            "label": _("追踪编号"),
            "fieldname": "name",
            "fieldtype": "Link",
            "options": "SO Line Tracker",
            "width": 170,
        },
        {
            "label": _("销售订单（SO）"),
            "fieldname": "sales_order",
            "fieldtype": "Link",
            "options": "Sales Order",
            "width": 140,
        },
        {"label": _("行号"), "fieldname": "so_item_idx", "fieldtype": "Int", "width": 60},
        {
            "label": _("客户"),
            "fieldname": "customer",
            "fieldtype": "Link",
            "options": "Customer",
            "width": 140,
        },
        {
            "label": _("成品编码"),
            "fieldname": "item_code",
            "fieldtype": "Link",
            "options": "Item",
            "width": 130,
        },
        {"label": _("数量"), "fieldname": "qty", "fieldtype": "Float", "width": 80},
        {"label": _("交期"), "fieldname": "delivery_date", "fieldtype": "Date", "width": 100},
        {"label": _("当前阶段"), "fieldname": "current_stage", "fieldtype": "Data", "width": 130},
        {
            "label": _("符方状态"),
            "fieldname": "spec_confirm_status",
            "fieldtype": "Data",
            "width": 95,
        },
        {
            "label": _("样板确认状态"),
            "fieldname": "sample_confirm_status",
            "fieldtype": "Data",
            "width": 105,
        },
        {
            "label": _("物料放行状态"),
            "fieldname": "material_release_status",
            "fieldtype": "Data",
            "width": 105,
        },
        {
            "label": _("当前责任岗位"),
            "fieldname": "current_owner_roles",
            "fieldtype": "Data",
            "width": 140,
        },
        {"label": _("阻塞原因"), "fieldname": "blocking_reason", "fieldtype": "Data", "width": 200},
        {
            "label": _("当前有效BOM"),
            "fieldname": "active_bom",
            "fieldtype": "Link",
            "options": "BOM",
            "width": 140,
        },
        {
            "label": _("采购请购单（PR）"),
            "fieldname": "material_request",
            "fieldtype": "Link",
            "options": "Material Request",
            "width": 140,
        },
        {
            "label": _("单价录入状态"),
            "fieldname": "pricing_status",
            "fieldtype": "Data",
            "width": 100,
        },
        {
            "label": _("关联采购订单（PO）"),
            "fieldname": "linked_purchase_orders",
            "fieldtype": "Data",
            "width": 160,
        },
        {
            "label": _("最近流转记录"),
            "fieldname": "latest_history",
            "fieldtype": "Data",
            "width": 220,
        },
    ]


def execute(
    filters: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Execute the SO Line Tracking Overview Script Report."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_access_tracker_view(roles, user=user):
        frappe.throw(_("无权查看销售订单行追踪总览"), frappe.PermissionError)

    flt = filters or {}
    rows = list_so_line_trackers(
        sales_order=flt.get("sales_order"),
        current_stage=flt.get("current_stage"),
        customer=flt.get("customer"),
    )

    item_filter = flt.get("item_code")
    if item_filter:
        rows = [row for row in rows if row.get("item_code") == item_filter]

    for row in rows:
        history = row.get("history") or []
        if history:
            latest = history[-1]
            event_type = latest.get("event_type", "")
            to_stage = latest.get("to_stage", "")
            actor = latest.get("actor", "")
            row["latest_history"] = f"{event_type}: {to_stage} ({actor})"
        else:
            row["latest_history"] = ""

    return get_columns(), rows
