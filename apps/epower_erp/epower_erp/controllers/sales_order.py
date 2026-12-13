from __future__ import annotations

from dataclasses import asdict
from typing import Any

import frappe
from frappe.utils import now_datetime

from epower_erp.controllers.common import apply_tracker_transition, resolve_actor_role
from epower_erp.controllers.procurement import release_supply_allocations_for_tracker
from epower_erp.rules.so_tracking import (
    SalesOrderLineInput,
    build_cancel_transition,
    build_initial_tracker_specs,
)


def on_sales_order_submit(doc: Any, method: str | None = None) -> None:
    """Create one SO Line Tracker per Sales Order Item upon Sales Order submission."""
    actor = frappe.session.user or "Administrator"
    actor_role = resolve_actor_role(actor, preferred_role="销售跟单")
    now = now_datetime()

    line_inputs = [
        SalesOrderLineInput(
            sales_order_item=item.name,
            idx=int(item.idx),
            item_code=item.item_code,
            item_name=item.item_name or item.item_code,
            qty=float(item.qty or 0),
            uom=item.uom or item.stock_uom or "",
            delivery_date=item.delivery_date,
            conversion_factor=float(
                item.get("conversion_factor")
                or (1 if item.get("uom") == item.get("stock_uom") else 0)
            ),
            stock_qty=(
                float(item.get("stock_qty"))
                if item.get("stock_qty") not in (None, "") and float(item.get("stock_qty") or 0) > 0
                else None
            ),
            stock_uom=str(item.get("stock_uom") or item.get("uom") or ""),
        )
        for item in (doc.items or [])
    ]

    specs = build_initial_tracker_specs(
        sales_order=doc.name,
        customer=doc.customer,
        order_delivery_date=doc.delivery_date,
        items=line_inputs,
        actor=actor,
        actor_role=actor_role,
        now=now,
    )

    for spec in specs:
        if frappe.db.exists("SO Line Tracker", {"sales_order_item": spec.sales_order_item}):
            continue

        tracker = frappe.get_doc(
            {
                "doctype": "SO Line Tracker",
                "sales_order": spec.sales_order,
                "sales_order_item": spec.sales_order_item,
                "so_item_idx": spec.so_item_idx,
                "customer": spec.customer,
                "item_code": spec.item_code,
                "item_name": spec.item_name,
                "qty": spec.qty,
                "uom": spec.uom,
                "stock_qty": spec.stock_qty,
                "stock_uom": spec.stock_uom,
                "conversion_factor": spec.conversion_factor,
                "delivery_date": spec.delivery_date,
                "current_stage": spec.current_stage,
                "spec_confirm_status": spec.spec_confirm_status,
                "sample_confirm_status": spec.sample_confirm_status,
                "material_release_status": spec.material_release_status,
                "bom_review_status": spec.bom_review_status,
                "pricing_status": spec.pricing_status,
                "blocking_reason": spec.blocking_reason,
                "current_owner_roles": spec.current_owner_roles,
                "stage_entered_at": spec.stage_entered_at,
                "history": [asdict(spec.initial_history)],
            }
        )
        tracker.insert(ignore_permissions=True)


def on_sales_order_cancel(doc: Any, method: str | None = None) -> None:
    """Mark linked SO Line Trackers as cancelled when their Sales Order is cancelled."""
    actor = frappe.session.user or "Administrator"
    actor_role = resolve_actor_role(actor, preferred_role="销售跟单")
    now = now_datetime()

    tracker_names = frappe.get_all(
        "SO Line Tracker",
        filters={"sales_order": doc.name},
        pluck="name",
    )
    for tracker_name in tracker_names:
        tracker = frappe.get_doc("SO Line Tracker", tracker_name, for_update=True)
        release_supply_allocations_for_tracker(
            tracker_name,
            reason=f"销售订单 {doc.name} 已取消",
            now=now,
        )
        updates, history = build_cancel_transition(
            current_stage=tracker.current_stage or "",
            actor=actor,
            actor_role=actor_role,
            now=now,
        )
        apply_tracker_transition(tracker, updates, history)
        tracker.save(ignore_permissions=True)
