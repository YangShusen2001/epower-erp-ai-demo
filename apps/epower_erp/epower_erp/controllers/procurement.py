from __future__ import annotations

from typing import Any

import frappe
from frappe import _
from frappe.utils import flt, getdate, now_datetime, nowdate

from epower_erp.controllers.common import (
    apply_tracker_transition,
    publish_tracker_update,
    resolve_actor_role,
)
from epower_erp.rules.procurement import (
    PRLinePricingState,
    build_po_gate_blocked_tracker_update,
    build_po_submitted_tracker_update,
    can_execute_purchase_order,
    can_generate_pr,
    evaluate_pr_pricing_readiness,
    validate_pr_generation_prerequisites,
)
from epower_erp.rules.rbac import BUSINESS_ROLES


def _item_price_is_valid_today(row: Any, today_str: str) -> bool:
    rate = float(row.get("price_list_rate") or 0)
    if rate <= 0:
        return False
    today_date = getdate(today_str)
    valid_from = row.get("valid_from")
    valid_upto = row.get("valid_upto")
    if valid_from and getdate(valid_from) > today_date:
        return False
    if valid_upto and getdate(valid_upto) < today_date:
        return False
    return True


def get_active_buying_item_price_rate(
    item_code: str,
    supplier: str = "",
    item_price_name: str = "",
) -> float | None:
    """Return active buying Item Price rate for item (and optional supplier), or None."""
    if not item_code:
        return None
    today_str = str(nowdate())
    cleaned_supplier = (supplier or "").strip()

    if item_price_name and frappe.db.exists("Item Price", item_price_name):
        ip = frappe.db.get_value(
            "Item Price",
            item_price_name,
            ["item_code", "buying", "price_list_rate", "supplier", "valid_from", "valid_upto"],
            as_dict=True,
        )
        if ip and int(ip.get("buying") or 0) == 1 and ip.get("item_code") == item_code:
            ip_supplier = str(ip.get("supplier") or "").strip()
            if (not ip_supplier or not cleaned_supplier or ip_supplier == cleaned_supplier) and (
                _item_price_is_valid_today(ip, today_str)
            ):
                return float(ip["price_list_rate"])

    candidates = frappe.get_all(
        "Item Price",
        filters={"item_code": item_code, "buying": 1},
        fields=["name", "supplier", "price_list_rate", "valid_from", "valid_upto", "modified"],
        order_by="modified desc",
    )
    if cleaned_supplier:
        for row in candidates:
            if str(row.get("supplier") or "").strip() == cleaned_supplier and (
                _item_price_is_valid_today(row, today_str)
            ):
                return float(row["price_list_rate"])

    for row in candidates:
        if not str(row.get("supplier") or "").strip() and _item_price_is_valid_today(
            row, today_str
        ):
            return float(row["price_list_rate"])
    return None


def _collect_po_tracker_names(doc: Any) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()

    def _add(val: Any) -> None:
        cleaned = str(val or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            names.append(cleaned)

    _add(doc.get("epower_so_line_tracker"))
    for row in doc.get("items") or []:
        _add(row.get("epower_so_line_tracker"))
        mr_name = str(row.get("material_request") or "").strip()
        if mr_name and frappe.db.exists("Material Request", mr_name):
            _add(frappe.db.get_value("Material Request", mr_name, "epower_so_line_tracker"))
    return names


def _record_po_gate_block_on_trackers(
    tracker_names: list[str],
    *,
    reason: str,
    actor: str,
    actor_role: str,
) -> None:
    """Persist explicit blocking_reason and audit row on trackers blocked from PO execution."""
    if not tracker_names:
        return
    now = now_datetime()
    for tracker_name in tracker_names:
        if not frappe.db.exists("SO Line Tracker", tracker_name):
            continue
        tracker = frappe.get_doc("SO Line Tracker", tracker_name)
        updates, history = build_po_gate_blocked_tracker_update(
            current_stage=str(tracker.get("current_stage") or ""),
            blocking_reason=reason,
            actor=actor,
            actor_role=actor_role,
            now=now,
        )
        apply_tracker_transition(tracker, updates, history)
        tracker.save(ignore_permissions=True)
        publish_tracker_update(tracker.name)


def build_pr_pricing_states(mr_doc: Any, tracker_name: str) -> list[PRLinePricingState]:
    """Build PRLinePricingState list for all items on a Material Request document."""
    states: list[PRLinePricingState] = []
    for row in mr_doc.get("items") or []:
        item_code = str(row.get("item_code") or "").strip()
        supplier = str(row.get("epower_designated_supplier") or "").strip()
        confirmed_raw = row.get("epower_confirmed_rate")
        confirmed_rate = (
            float(confirmed_raw)
            if confirmed_raw not in (None, "") and float(confirmed_raw) > 0
            else None
        )
        ip_rate = get_active_buying_item_price_rate(
            item_code=item_code,
            supplier=supplier,
            item_price_name=str(row.get("epower_item_price") or ""),
        )
        states.append(
            PRLinePricingState(
                material_request_item=str(row.name),
                item_code=item_code,
                item_name=str(row.get("item_name") or item_code),
                qty=float(row.get("qty") or 0),
                uom=str(row.get("uom") or row.get("stock_uom") or "Nos"),
                schedule_date=getdate(
                    row.get("schedule_date") or mr_doc.get("schedule_date") or nowdate()
                ),
                warehouse=str(row.get("warehouse") or ""),
                designated_supplier=supplier,
                confirmed_rate=confirmed_rate,
                active_item_price_rate=ip_rate,
                material_request=str(mr_doc.name),
                tracker_name=tracker_name,
            )
        )
    return states


def _validate_material_request_gate(doc: Any) -> None:
    tracker_name = str(doc.get("epower_so_line_tracker") or "").strip()
    if not tracker_name:
        return

    user = frappe.session.user or "Administrator"
    roles = frappe.get_roles(user)
    if not can_generate_pr(roles, user=user):
        frappe.throw(_("仅计划员或系统管理员可创建或提交采购请购单（PR）"), frappe.PermissionError)

    if not frappe.db.exists("SO Line Tracker", tracker_name):
        frappe.throw(_("未找到关联的销售订单行追踪记录: {0}").format(tracker_name))

    tracker = frappe.db.get_value(
        "SO Line Tracker",
        tracker_name,
        ["current_stage", "bom_review_status", "active_bom", "material_request"],
        as_dict=True,
    )
    if not tracker:
        frappe.throw(_("未找到关联的销售订单行追踪记录: {0}").format(tracker_name))

    active_bom = str(tracker.get("active_bom") or "")
    bom_docstatus = (
        int(frappe.db.get_value("BOM", active_bom, "docstatus") or 0)
        if active_bom and frappe.db.exists("BOM", active_bom)
        else 0
    )
    existing_mr = str(tracker.get("material_request") or "")
    if existing_mr == doc.name:
        existing_mr = ""

    try:
        validate_pr_generation_prerequisites(
            current_stage=str(tracker.get("current_stage") or ""),
            bom_review_status=str(tracker.get("bom_review_status") or ""),
            active_bom=active_bom,
            bom_docstatus=bom_docstatus,
            existing_material_request=existing_mr,
        )
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)

    items = doc.get("items") or []
    if not items:
        frappe.throw(_("采购请购单（PR）至少需要一条净缺口物料明细"), frappe.ValidationError)
    for row in items:
        if float(row.get("qty") or 0) <= 0:
            frappe.throw(
                _("不允许创建零数量请购行：{0}").format(row.get("item_code") or ""),
                frappe.ValidationError,
            )


def on_material_request_validate(doc: Any, method: str | None = None) -> None:
    """Enforce approved-BOM prerequisite and non-zero quantities on draft/submit MR."""
    if doc.docstatus == 1 and doc.get("_action") != "submit":
        return
    _validate_material_request_gate(doc)


def on_material_request_before_submit(doc: Any, method: str | None = None) -> None:
    """Re-verify approved BOM and non-zero shortage rows before MR submit."""
    _validate_material_request_gate(doc)


def _validate_purchase_order_gate(doc: Any, *, is_submit: bool) -> None:
    user = frappe.session.user or "Administrator"
    roles = frappe.get_roles(user)
    tracker_names = _collect_po_tracker_names(doc)
    is_tracked = bool(tracker_names) or any(
        bool(row.get("material_request")) for row in (doc.get("items") or [])
    )

    if (is_tracked or any(role in BUSINESS_ROLES for role in roles)) and not (
        can_execute_purchase_order(roles, user=user)
    ):
        frappe.throw(_("仅执行采购或系统管理员可创建或提交采购订单（PO）"), frappe.PermissionError)

    if not is_tracked and not is_submit:
        return

    actor_role = resolve_actor_role(user, preferred_role="执行采购")

    def _fail(reason: str) -> None:
        if is_tracked:
            _record_po_gate_block_on_trackers(
                tracker_names,
                reason=reason,
                actor=user,
                actor_role=actor_role,
            )
        frappe.throw(_(reason), frappe.ValidationError)

    supplier = str(doc.get("supplier") or "").strip()
    if not supplier:
        _fail("禁止执行采购：采购订单（PO）必须指定有效供应商")
    if frappe.db.get_value("Supplier", supplier, "disabled"):
        _fail(f"禁止执行采购：供应商 {supplier} 已停用")

    items = doc.get("items") or []
    if not items:
        _fail("禁止执行采购：采购订单（PO）至少包含一条物料明细")

    mr_states: list[PRLinePricingState] = []
    violation_reasons: list[str] = []
    seen_mr_items: set[str] = set()
    header_mr = str(doc.get("epower_source_material_request") or "").strip()

    for row in items:
        item_code = str(row.get("item_code") or "").strip()
        qty = float(row.get("qty") or 0)
        rate = float(row.get("rate") or 0)
        if qty <= 0:
            violation_reasons.append(f"{item_code}：采购数量必须大于 0")
        if rate <= 0:
            violation_reasons.append(f"{item_code}：缺少有效采购单价")

        mr_item_name = str(row.get("material_request_item") or "").strip()
        row_mr_name = str(row.get("material_request") or header_mr).strip()
        row_tracker = str(
            row.get("epower_so_line_tracker") or doc.get("epower_so_line_tracker") or ""
        ).strip()
        if not row_mr_name and row_tracker and frappe.db.exists("SO Line Tracker", row_tracker):
            row_mr_name = str(
                frappe.db.get_value("SO Line Tracker", row_tracker, "material_request") or ""
            ).strip()

        if not mr_item_name and row_mr_name and frappe.db.exists("Material Request", row_mr_name):
            matched_mri = frappe.db.get_value(
                "Material Request Item",
                {"parent": row_mr_name, "parenttype": "Material Request", "item_code": item_code},
                "name",
            )
            if matched_mri:
                mr_item_name = str(matched_mri)

        if mr_item_name and frappe.db.exists("Material Request Item", mr_item_name):
            mr_doc = frappe.get_doc(
                "Material Request",
                str(frappe.db.get_value("Material Request Item", mr_item_name, "parent") or ""),
            )
            matching_states = [
                st
                for st in build_pr_pricing_states(mr_doc, row_tracker)
                if st.material_request_item == mr_item_name
            ]
            if matching_states:
                st = matching_states[0]
                if st.designated_supplier and st.designated_supplier != supplier:
                    violation_reasons.append(
                        f"{item_code}：PO 供应商（{supplier}）与核定供应商"
                        f"（{st.designated_supplier}）不一致"
                    )
                if mr_item_name not in seen_mr_items:
                    seen_mr_items.add(mr_item_name)
                    mr_states.append(st)
                continue

        if is_tracked or is_submit:
            active_ip_rate = get_active_buying_item_price_rate(
                item_code=item_code,
                supplier=supplier,
            )
            if active_ip_rate is None or active_ip_rate <= 0:
                violation_reasons.append(f"{item_code}：缺少有效采购价目（Item Price）")

    if mr_states:
        readiness = evaluate_pr_pricing_readiness(mr_states)
        if not readiness.is_ready:
            violation_reasons.insert(0, readiness.blocking_reason)

    if violation_reasons:
        deduped = list(dict.fromkeys(violation_reasons))
        _fail("；".join(deduped))


def on_purchase_order_validate(doc: Any, method: str | None = None) -> None:
    """Block saving tracked POs without designated supplier and valid purchase unit price."""
    if doc.docstatus == 1:
        return
    _validate_purchase_order_gate(doc, is_submit=False)


def on_purchase_order_before_submit(doc: Any, method: str | None = None) -> None:
    """Enforce pricing/supplier hard gate and mute external supplier emails on PO submit."""
    _validate_purchase_order_gate(doc, is_submit=True)
    doc.flags.mute_emails = True


def query_linked_pos_for_tracker(
    tracker_name: str, material_request: str
) -> list[dict[str, Any]]:
    """Return deduplicated non-cancelled Purchase Order summaries linked to a tracker."""
    or_filters: list[list[Any]] = [
        ["Purchase Order", "epower_so_line_tracker", "=", tracker_name],
        ["Purchase Order Item", "epower_so_line_tracker", "=", tracker_name],
    ]
    if material_request:
        or_filters.append(
            ["Purchase Order", "epower_source_material_request", "=", material_request]
        )
        or_filters.append(["Purchase Order Item", "material_request", "=", material_request])

    rows = frappe.get_all(
        "Purchase Order",
        filters=[["Purchase Order", "docstatus", "in", [0, 1]]],
        or_filters=or_filters,
        fields=[
            "name",
            "supplier",
            "docstatus",
            "status",
            "schedule_date",
            "grand_total",
            "currency",
            "creation",
        ],
        order_by="creation asc",
        distinct=True,
    )
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for row in rows:
        po_name = str(row.get("name") or "")
        if not po_name or po_name in seen:
            continue
        seen.add(po_name)
        result.append(
            {
                "name": po_name,
                "supplier": str(row.get("supplier") or ""),
                "docstatus": int(row.get("docstatus") or 0),
                "status": str(row.get("status") or ""),
                "schedule_date": str(row.get("schedule_date") or ""),
                "grand_total": float(row.get("grand_total") or 0),
                "currency": str(row.get("currency") or "CNY"),
            }
        )
    return result


def _all_mr_lines_covered_by_submitted_po(material_request: str) -> bool:
    if not material_request or not frappe.db.exists("Material Request", material_request):
        return True
    mr_items = frappe.get_all(
        "Material Request Item",
        filters={"parent": material_request, "parenttype": "Material Request"},
        fields=["name", "qty", "stock_qty"],
    )
    if not mr_items:
        return True
    mr_item_names = [str(row["name"]) for row in mr_items]
    po_items = frappe.get_all(
        "Purchase Order Item",
        filters={
            "material_request_item": ["in", mr_item_names],
            "docstatus": 1,
        },
        fields=["material_request_item", "qty", "stock_qty"],
    )
    ordered_by_mri: dict[str, float] = {}
    for row in po_items:
        mri_name = str(row.get("material_request_item") or "")
        ordered_qty = flt(row.get("stock_qty")) or flt(row.get("qty"))
        ordered_by_mri[mri_name] = ordered_by_mri.get(mri_name, 0.0) + ordered_qty

    for mr_row in mr_items:
        required_qty = flt(mr_row.get("stock_qty")) or flt(mr_row.get("qty"))
        if ordered_by_mri.get(str(mr_row["name"]), 0.0) + 1e-6 < required_qty:
            return False
    return True


def on_purchase_order_submit(doc: Any, method: str | None = None) -> None:
    """Update linked SO Line Tracker(s) upon formal PO submit inside ERPNext."""
    tracker_names = _collect_po_tracker_names(doc)
    if not tracker_names:
        return

    user = frappe.session.user or "Administrator"
    actor_role = resolve_actor_role(user, preferred_role="执行采购")
    now = now_datetime()

    for tracker_name in tracker_names:
        if not frappe.db.exists("SO Line Tracker", tracker_name):
            continue
        tracker = frappe.get_doc("SO Line Tracker", tracker_name)
        material_request = str(tracker.get("material_request") or "")
        linked_rows = query_linked_pos_for_tracker(tracker.name, material_request)
        all_pos = [str(row["name"]) for row in linked_rows]
        if doc.name not in all_pos:
            all_pos.append(doc.name)
        draft_pos = [
            str(row["name"])
            for row in linked_rows
            if int(row.get("docstatus") or 0) == 0 and str(row["name"]) != doc.name
        ]
        all_covered = _all_mr_lines_covered_by_submitted_po(material_request)

        updates, history = build_po_submitted_tracker_update(
            current_stage=str(tracker.get("current_stage") or ""),
            all_linked_pos=all_pos,
            remaining_draft_pos=draft_pos,
            submitted_po=doc.name,
            all_pr_lines_covered=all_covered,
            actor=user,
            actor_role=actor_role,
            now=now,
        )
        apply_tracker_transition(tracker, updates, history)
        tracker.save(ignore_permissions=True)
        publish_tracker_update(tracker.name)
