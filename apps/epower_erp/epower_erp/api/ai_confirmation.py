"""Atomic write boundary for human-confirmed AI drafts."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID

import frappe

from epower_erp.api.bom_review import create_bom_draft_for_tracker
from epower_erp.api.procurement import record_pr_item_pricing


def _sales_order(body: dict[str, Any]) -> dict[str, Any]:
    # Allow-list fields. Native insert and submit retain the caller's ERP permissions.
    order = frappe.get_doc(
        {
            "doctype": "Sales Order",
            **{
                k: body[k]
                for k in ("customer", "company", "delivery_date", "selling_price_list")
                if body.get(k)
            },
            "items": [
                {k: row[k] for k in ("item_code", "qty", "rate", "uom", "warehouse") if k in row}
                | {"delivery_date": row.get("delivery_date") or body["delivery_date"]}
                for row in body["items"]
            ],
        }
    )
    order.flags.mute_emails = True
    order.insert()
    if body.get("submit", True):
        order.submit()
    return {
        "sales_order": order.name,
        "docstatus": int(order.docstatus),
        "customer": order.customer,
        "delivery_date": str(order.delivery_date),
        "trackers": frappe.get_all(
            "SO Line Tracker",
            filters={"sales_order": order.name},
            order_by="so_item_idx",
            pluck="name",
        ),
    }


@frappe.whitelist(methods=["POST"])
def confirm_draft(draft_id: str, kind: str, payload: str | dict[str, Any]) -> dict[str, Any]:
    """The receipt PK serializes retries, including after a lost HTTP response."""
    try:
        key = str(UUID(draft_id))
    except ValueError:
        frappe.throw("草案编号无效")
        raise
    body = json.loads(payload) if isinstance(payload, str) else payload
    if kind not in ("so", "bom", "pricing") or not isinstance(body, dict):
        frappe.throw("草案类型或内容无效")
    user = frappe.session.user
    digest = hashlib.sha256(json.dumps([user, kind, body], sort_keys=True).encode()).hexdigest()
    # INSERT ... ON DUPLICATE acquires the same row lock on a concurrent request.
    # A failed business write rolls back the receipt in the same Frappe transaction.
    frappe.db.sql(
        """
        INSERT INTO `tabAI Confirmation Receipt`
        (name,draft_id,owner,modified_by,creation,modified,request_hash)
        VALUES (%s,%s,%s,%s,NOW(6),NOW(6),%s)
        ON DUPLICATE KEY UPDATE name=name
        """,
        (key, key, user, user, digest),
    )
    receipt = frappe.get_doc("AI Confirmation Receipt", key, for_update=True)
    if receipt.request_hash != digest:
        frappe.throw("草案已绑定其他确认内容或用户")
    if receipt.result_json:
        return dict(json.loads(receipt.result_json))

    if kind == "so":
        result = _sales_order(body)
    else:
        tracker = frappe.get_doc("SO Line Tracker", body["tracker_name"], for_update=True)
        if tracker.item_code != body["finished_item_code"]:
            frappe.throw("草案成品已改变，请重新生成")
        if kind == "bom":
            result = create_bom_draft_for_tracker(tracker.name, body["items"])
        else:
            if tracker.material_request != body["material_request"]:
                frappe.throw("草案关联请购单已改变，请重新生成")
            for row in body["items"]:
                if row.get("material_request_item") and not frappe.db.exists(
                    "Material Request Item",
                    {
                        "parent": tracker.material_request,
                        "name": row["material_request_item"],
                        "item_code": row["item_code"],
                    },
                ):
                    frappe.throw("报价物料与请购明细不匹配")
            result = record_pr_item_pricing(tracker.name, body["items"])
    frappe.db.set_value("AI Confirmation Receipt", key, "result_json", json.dumps(result))
    return result
