from __future__ import annotations

import json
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
    build_mr_cancelled_tracker_update,
    build_po_cancelled_tracker_update,
    build_po_gate_blocked_tracker_update,
    build_po_submitted_tracker_update,
    can_execute_purchase_order,
    can_generate_pr,
    evaluate_pr_pricing_readiness,
    validate_pr_generation_prerequisites,
)
from epower_erp.rules.rbac import BUSINESS_ROLES
from epower_erp.rules.so_tracking import (
    PRICING_NOT_STARTED,
    STAGE_MATERIALS_READY,
    STAGE_PENDING_PR,
    HistoryEntrySpec,
)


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
    *,
    currency: str,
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
            [
                "item_code",
                "buying",
                "price_list_rate",
                "supplier",
                "valid_from",
                "valid_upto",
                "currency",
            ],
            as_dict=True,
        )
        if not ip or ip.currency != currency:
            return None
        if ip and int(ip.get("buying") or 0) == 1 and ip.get("item_code") == item_code:
            ip_supplier = str(ip.get("supplier") or "").strip()
            if (not ip_supplier or not cleaned_supplier or ip_supplier == cleaned_supplier) and (
                _item_price_is_valid_today(ip, today_str)
            ):
                return float(ip["price_list_rate"])

    candidates = frappe.get_all(
        "Item Price",
        filters={"item_code": item_code, "buying": 1, "currency": currency},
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


def release_supply_allocations_for_tracker(
    tracker_name: str,
    *,
    reason: str,
    now: Any = None,
) -> int:
    """Release all active SO Supply Allocation rows held by an SO Line Tracker."""
    if not tracker_name or not frappe.db.exists("DocType", "SO Supply Allocation"):
        return 0
    active_names = frappe.db.sql(
        """SELECT name FROM `tabSO Supply Allocation`
           WHERE so_line_tracker=%s AND status='已占用' FOR UPDATE""",
        (tracker_name,),
    )
    if not active_names:
        return 0
    ts = now or now_datetime()
    cleaned_reason = (reason or "")[:140]
    for (alloc_name,) in active_names:
        frappe.db.set_value(
            "SO Supply Allocation",
            alloc_name,
            {
                "status": "已释放",
                "released_at": ts,
                "release_reason": cleaned_reason,
            },
        )
    return len(active_names)


def has_lost_supply(material_request: str) -> bool:
    """A cancelled shared PO invalidates the original net-shortage calculation."""
    if not material_request:
        return False
    lost = frappe.db.sql(
        """SELECT item_code FROM `tabSO Supply Allocation`
           WHERE material_request=%s
             AND gross_qty - net_shortage_qty - allocated_stock_qty - allocated_po_qty > 0.000001
           LIMIT 1 FOR UPDATE""",
        (material_request,),
    )
    return bool(lost)


def require_current_supply(material_request: str) -> None:
    if has_lost_supply(material_request):
        frappe.throw("共享在途已取消，请撤销关联采购订单后由计划员重新核算净缺口")


def release_po_allocations_on_po_cancel(
    po_name: str,
    *,
    reason: str,
    now: Any = None,
) -> int:
    """Remove cancelled Purchase Order slices from active SO Supply Allocation rows."""
    if not po_name or not frappe.db.exists("DocType", "SO Supply Allocation"):
        return 0
    rows = frappe.db.sql(
        """SELECT name, so_line_tracker, allocated_stock_qty, allocated_po_details
           FROM `tabSO Supply Allocation`
           WHERE status='已占用' AND allocated_po_qty>0 FOR UPDATE""",
        as_dict=True,
    )
    updated = 0
    ts = now or now_datetime()
    cleaned_reason = (reason or "")[:140]
    for row in rows:
        raw_details = str(row.get("allocated_po_details") or "").strip()
        if not raw_details:
            continue
        try:
            slices = json.loads(raw_details)
        except ValueError:
            continue
        if not isinstance(slices, list):
            continue
        kept = [
            s
            for s in slices
            if isinstance(s, dict) and str(s.get("purchase_order") or "") != po_name
        ]
        if len(kept) == len(slices):
            continue
        new_po_qty = round(sum(flt(s.get("qty")) for s in kept), 6)
        stock_qty = flt(row.get("allocated_stock_qty"))
        update_vals: dict[str, Any] = {
            "allocated_po_qty": new_po_qty,
            "allocated_po_details": json.dumps(kept, ensure_ascii=False),
        }
        if stock_qty <= 1e-9 and new_po_qty <= 1e-9:
            update_vals.update(
                {
                    "status": "已释放",
                    "released_at": ts,
                    "release_reason": cleaned_reason,
                }
            )
        frappe.db.set_value("SO Supply Allocation", row["name"], update_vals)
        tracker = frappe.get_doc("SO Line Tracker", row.so_line_tracker, for_update=True)
        if tracker.current_stage == STAGE_MATERIALS_READY:
            # A general PO can supply multiple ready orders without a direct tracker link.
            release_supply_allocations_for_tracker(tracker.name, reason=reason, now=ts)
            note = f"{reason}，请重新核算净缺口"
            apply_tracker_transition(
                tracker,
                dict(
                    current_stage=STAGE_PENDING_PR,
                    current_owner_roles="计划员",
                    stage_entered_at=ts,
                    blocking_reason=note,
                    pricing_status=PRICING_NOT_STARTED,
                ),
                HistoryEntrySpec(
                    event_time=ts,
                    event_type="采购订单取消",
                    from_stage=tracker.current_stage,
                    to_stage=STAGE_PENDING_PR,
                    actor=frappe.session.user,
                    actor_role="执行采购",
                    note=note,
                ),
            )
            tracker.save(ignore_permissions=True)
            publish_tracker_update(tracker.name)
        elif tracker.material_request:
            note = f"{reason}，请撤销关联采购订单后由计划员重新核算净缺口"
            apply_tracker_transition(
                tracker,
                dict(
                    current_stage=STAGE_PENDING_PR,
                    current_owner_roles="计划员",
                    stage_entered_at=ts,
                    blocking_reason=note,
                ),
                HistoryEntrySpec(
                    event_time=ts,
                    event_type="采购订单取消",
                    from_stage=tracker.current_stage,
                    to_stage=STAGE_PENDING_PR,
                    actor=frappe.session.user,
                    actor_role="执行采购",
                    note=note,
                ),
            )
            tracker.save(ignore_permissions=True)
            publish_tracker_update(tracker.name)
        updated += 1
    return updated


def _write_po_gate_block_rows(
    tracker_names: list[str],
    *,
    reason: str,
    actor: str,
    actor_role: str,
    now: Any,
) -> None:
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


def _record_po_gate_block_on_trackers(
    tracker_names: list[str],
    *,
    reason: str,
    actor: str,
    actor_role: str,
) -> None:
    """Persist blocking_reason and audit row even if Frappe rolls back the outer exception tx."""
    if not tracker_names:
        return
    now = now_datetime()
    captured_names = list(tracker_names)
    _write_po_gate_block_rows(
        captured_names,
        reason=reason,
        actor=actor,
        actor_role=actor_role,
        now=now,
    )

    def _persist_after_rollback() -> None:
        if not any(frappe.db.exists("SO Line Tracker", name) for name in captured_names):
            return
        _write_po_gate_block_rows(
            captured_names,
            reason=reason,
            actor=actor,
            actor_role=actor_role,
            now=now,
        )
        frappe.db.commit()

    frappe.db.after_rollback.add(_persist_after_rollback)


def build_pr_pricing_states(mr_doc: Any, tracker_name: str) -> list[PRLinePricingState]:
    """Build PRLinePricingState list for all items on a Material Request document."""
    currency = frappe.db.get_value("Company", mr_doc.company, "default_currency")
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
            currency=currency,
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

    if is_tracked and doc.currency != frappe.db.get_value(
        "Company", doc.company, "default_currency"
    ):
        _fail("禁止执行采购：PO 币种必须与核定采购币种一致")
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

        require_current_supply(row_mr_name)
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
            require_current_supply(mr_doc.name)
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
                currency=doc.currency,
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
    tracker_name: str,
    material_request: str,
    *,
    exclude_po: str = "",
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

    filters: list[list[Any]] = [["Purchase Order", "docstatus", "in", [0, 1]]]
    if exclude_po:
        filters.append(["Purchase Order", "name", "!=", exclude_po])

    rows = frappe.get_all(
        "Purchase Order",
        filters=filters,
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


def get_uncovered_mr_item_quantities(
    material_request: str,
    *,
    include_draft_pos: bool = True,
    exclude_po: str = "",
) -> dict[str, float]:
    """Return remaining uncovered quantity per Material Request Item across active POs."""
    if not material_request or not frappe.db.exists("Material Request", material_request):
        return {}
    mr_items = frappe.get_all(
        "Material Request Item",
        filters={"parent": material_request, "parenttype": "Material Request"},
        fields=["name", "qty", "stock_qty"],
    )
    if not mr_items:
        return {}
    mr_item_names = [str(row["name"]) for row in mr_items]
    docstatuses = [0, 1] if include_draft_pos else [1]
    po_filters: dict[str, Any] = {
        "material_request_item": ["in", mr_item_names],
        "docstatus": ["in", docstatuses],
    }
    if exclude_po:
        po_filters["parent"] = ["!=", exclude_po]
    po_items = frappe.get_all(
        "Purchase Order Item",
        filters=po_filters,
        fields=["material_request_item", "qty", "stock_qty"],
    )
    ordered_by_mri: dict[str, float] = {}
    for row in po_items:
        mri_name = str(row.get("material_request_item") or "")
        ordered_qty = flt(row.get("stock_qty")) or flt(row.get("qty"))
        ordered_by_mri[mri_name] = ordered_by_mri.get(mri_name, 0.0) + ordered_qty

    uncovered: dict[str, float] = {}
    for mr_row in mr_items:
        mri_name = str(mr_row["name"])
        required_qty = flt(mr_row.get("stock_qty")) or flt(mr_row.get("qty"))
        remaining = max(0.0, round(required_qty - ordered_by_mri.get(mri_name, 0.0), 6))
        if remaining > 1e-6:
            uncovered[mri_name] = remaining
    return uncovered


def _all_mr_lines_covered_by_submitted_po(
    material_request: str,
    *,
    exclude_po: str = "",
) -> bool:
    if not material_request or not frappe.db.exists("Material Request", material_request):
        return True
    uncovered = get_uncovered_mr_item_quantities(
        material_request,
        include_draft_pos=False,
        exclude_po=exclude_po,
    )
    return len(uncovered) == 0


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


def on_material_request_cancel(doc: Any, method: str | None = None) -> None:
    """Release supply allocations and revert tracker to 待采购请购 when its PR is cancelled."""
    tracker_name = str(doc.get("epower_so_line_tracker") or "").strip()
    if not tracker_name:
        return
    now = now_datetime()
    release_supply_allocations_for_tracker(
        tracker_name,
        reason=f"采购请购单 {doc.name} 已取消",
        now=now,
    )
    if not frappe.db.exists("SO Line Tracker", tracker_name):
        return
    tracker = frappe.get_doc("SO Line Tracker", tracker_name)
    if str(tracker.get("material_request") or "") != str(doc.name):
        return
    user = frappe.session.user or "Administrator"
    actor_role = resolve_actor_role(user, preferred_role="计划员")
    updates, history = build_mr_cancelled_tracker_update(
        current_stage=str(tracker.get("current_stage") or ""),
        cancelled_mr=str(doc.name),
        actor=user,
        actor_role=actor_role,
        now=now,
    )
    apply_tracker_transition(tracker, updates, history)
    tracker.save(ignore_permissions=True)
    publish_tracker_update(tracker.name)


def _sync_trackers_on_po_removed(doc: Any, *, exclude_po: str = "") -> None:
    now = now_datetime()
    release_po_allocations_on_po_cancel(
        str(doc.name),
        reason=f"采购订单 {doc.name} 已取消或删除",
        now=now,
    )
    tracker_names = _collect_po_tracker_names(doc)
    if not tracker_names:
        return
    user = frappe.session.user or "Administrator"
    actor_role = resolve_actor_role(user, preferred_role="执行采购")
    for tracker_name in tracker_names:
        if not frappe.db.exists("SO Line Tracker", tracker_name):
            continue
        tracker = frappe.get_doc("SO Line Tracker", tracker_name)
        material_request = str(tracker.get("material_request") or "")
        linked_rows = query_linked_pos_for_tracker(
            tracker.name, material_request, exclude_po=exclude_po
        )
        remaining_pos = [str(row["name"]) for row in linked_rows]
        draft_pos = [str(row["name"]) for row in linked_rows if int(row.get("docstatus") or 0) == 0]
        all_covered = _all_mr_lines_covered_by_submitted_po(material_request, exclude_po=exclude_po)
        if tracker.current_stage == STAGE_PENDING_PR and material_request:
            # Keep the recalculation gate while outstanding dedicated POs are unwound.
            tracker.db_set("linked_purchase_orders", ", ".join(remaining_pos))
            publish_tracker_update(tracker.name)
            continue
        updates, history = build_po_cancelled_tracker_update(
            current_stage=str(tracker.get("current_stage") or ""),
            remaining_pos=remaining_pos,
            remaining_draft_pos=draft_pos,
            cancelled_po=str(doc.name),
            all_pr_lines_covered=all_covered,
            actor=user,
            actor_role=actor_role,
            now=now,
        )
        apply_tracker_transition(tracker, updates, history)
        tracker.save(ignore_permissions=True)
        publish_tracker_update(tracker.name)


def on_purchase_order_cancel(doc: Any, method: str | None = None) -> None:
    """Release general-PO allocations and update linked SO Line Trackers when PO cancels."""
    _sync_trackers_on_po_removed(doc, exclude_po=str(doc.name))


def on_purchase_order_trash(doc: Any, method: str | None = None) -> None:
    """Update linked SO Line Trackers when a draft PO is deleted."""
    _sync_trackers_on_po_removed(doc, exclude_po=str(doc.name))
