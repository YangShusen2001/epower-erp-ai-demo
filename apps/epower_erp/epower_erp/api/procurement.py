from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date
from typing import Any

import frappe
from frappe import _
from frappe.utils import flt, getdate, now_datetime, nowdate

from epower_erp.controllers.bom import bom_items_to_snapshots
from epower_erp.controllers.common import (
    apply_tracker_transition,
    get_tracker_or_throw,
    publish_tracker_update,
    resolve_actor_role,
)
from epower_erp.controllers.procurement import (
    _record_po_gate_block_on_trackers,
    build_pr_pricing_states,
    get_uncovered_mr_item_quantities,
    has_lost_supply,
    query_linked_pos_for_tracker,
    require_current_supply,
)
from epower_erp.patches.v1_0.backfill_tracker_stock_uom import _lookup_item_uom_factor
from epower_erp.rules.procurement import (
    ExistingSupplyAllocation,
    InventorySupplyInput,
    OpenPOLineInput,
    PRLinePricingState,
    build_materials_ready_tracker_update,
    build_po_drafts_created_tracker_update,
    build_pr_created_tracker_update,
    build_pricing_updated_tracker_update,
    can_execute_purchase_order,
    can_generate_pr,
    can_record_purchase_pricing,
    compute_net_shortage_plan,
    evaluate_pr_pricing_readiness,
    plan_purchase_orders_by_supplier,
    resolve_required_date,
    summarize_on_time_supply,
    validate_pr_generation_prerequisites,
    validate_pricing_entry,
)
from epower_erp.rules.rbac import (
    can_access_tracker_view,
    can_view_purchase_pricing,
    strip_sensitive_purchasing_fields,
)
from epower_erp.rules.so_tracking import (
    STAGE_CANCELLED,
    STAGE_MATERIALS_READY,
    STAGE_PO_COMPLETED,
)


def _parse_json_mapping(raw: str | dict[str, Any] | None) -> dict[str, str]:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items() if v not in (None, "")}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        return {}
    return {str(k): str(v) for k, v in parsed.items() if v not in (None, "")}


def _parse_json_list(raw: str | list[Any] | None) -> list[Any]:
    if not raw:
        return []
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            parsed = json.loads(stripped)
            return list(parsed) if isinstance(parsed, list) else [parsed]
        return [part.strip() for part in stripped.split(",") if part.strip()]
    return list(raw)


def _resolve_company_and_currency(tracker: Any) -> tuple[str, str]:
    company = ""
    if tracker.get("sales_order") and frappe.db.exists("Sales Order", tracker.sales_order):
        company = str(frappe.db.get_value("Sales Order", tracker.sales_order, "company") or "")
    if not company:
        company = str(
            frappe.defaults.get_global_default("company")
            or frappe.db.get_value("Company", {}, "name")
            or ""
        )
    if not company:
        frappe.throw(_("系统中尚未配置默认公司，请先创建公司"), frappe.ValidationError)
    currency = str(frappe.db.get_value("Company", company, "default_currency") or "")
    if not currency:
        frappe.throw(_("公司未设置采购币种"), frappe.ValidationError)
    return company, currency


def _resolve_default_warehouse(tracker: Any, company: str) -> str:
    so_item_name = str(tracker.get("sales_order_item") or "").strip()
    if so_item_name and frappe.db.exists("Sales Order Item", so_item_name):
        wh = frappe.db.get_value("Sales Order Item", so_item_name, "warehouse")
        if wh:
            return str(wh)
    wh = frappe.db.get_value(
        "Warehouse",
        {"company": company, "is_group": 0, "disabled": 0},
        "name",
    )
    if not wh:
        wh_err = _("公司 {0} 缺少可用明细仓库，请先创建仓库").format(company)
        frappe.throw(wh_err, frappe.ValidationError)
    return str(wh)


def _resolve_buying_price_list(currency: str) -> str:
    buying_default = frappe.db.get_single_value("Buying Settings", "buying_price_list")
    if buying_default and frappe.db.exists(
        "Price List", {"name": buying_default, "enabled": 1, "buying": 1, "currency": currency}
    ):
        return str(buying_default)
    pl = frappe.db.get_value(
        "Price List",
        {"buying": 1, "enabled": 1, "currency": currency},
        "name",
    )
    if pl:
        return str(pl)
    frappe.throw(_("缺少启用的 {0} 采购价目表").format(currency), frappe.ValidationError)
    raise ValueError(currency)


def _fetch_existing_allocations(
    item_codes: list[str],
    company: str,
    *,
    exclude_tracker: str = "",
    lock: bool = False,
) -> dict[str, ExistingSupplyAllocation]:
    if not item_codes or not frappe.db.exists("DocType", "SO Supply Allocation"):
        return {}
    # A plain SELECT can see a pre-lock snapshot under MariaDB REPEATABLE READ.
    rows = frappe.db.sql(
        """
        SELECT item_code, allocated_stock_qty, allocated_po_qty, allocated_po_details
        FROM `tabSO Supply Allocation`
        WHERE company=%s AND item_code IN %s AND status='已占用' AND so_line_tracker != %s
        """
        + (" FOR UPDATE" if lock else ""),
        (company, tuple(item_codes), exclude_tracker),
        as_dict=True,
    )
    stock_by_item: dict[str, float] = {}
    po_by_item_row: dict[str, dict[str, float]] = {}
    unassigned_po_by_item: dict[str, float] = {}

    for row in rows:
        code = str(row.get("item_code") or "")
        if not code:
            continue
        stock_by_item[code] = stock_by_item.get(code, 0.0) + flt(row.get("allocated_stock_qty"))
        allocated_po_qty = flt(row.get("allocated_po_qty"))
        raw_details = str(row.get("allocated_po_details") or "").strip()
        if allocated_po_qty <= 0:
            continue
        parsed_slices: list[dict[str, Any]] = []
        if raw_details:
            try:
                loaded = json.loads(raw_details)
                if isinstance(loaded, list):
                    parsed_slices = [s for s in loaded if isinstance(s, dict)]
            except ValueError:
                parsed_slices = []
        if not parsed_slices:
            unassigned_po_by_item[code] = unassigned_po_by_item.get(code, 0.0) + allocated_po_qty
            continue
        item_po_map = po_by_item_row.setdefault(code, {})
        for sl in parsed_slices:
            sl_qty = flt(sl.get("qty"))
            if sl_qty <= 0:
                continue
            poi_name = str(sl.get("purchase_order_item") or "").strip()
            if poi_name:
                item_po_map[poi_name] = item_po_map.get(poi_name, 0.0) + sl_qty
            else:
                unassigned_po_by_item[code] = unassigned_po_by_item.get(code, 0.0) + sl_qty

    result: dict[str, ExistingSupplyAllocation] = {}
    for code in item_codes:
        result[code] = ExistingSupplyAllocation(
            allocated_stock_qty=stock_by_item.get(code, 0.0),
            allocated_po_by_item=po_by_item_row.get(code, {}),
            unassigned_allocated_po_qty=unassigned_po_by_item.get(code, 0.0),
        )
    return result


def _fetch_supplies_for_items(
    item_codes: list[str],
    company: str,
    required_dates_by_item: dict[str, date],
    *,
    exclude_tracker: str = "",
    lock: bool = False,
) -> dict[str, InventorySupplyInput]:
    if not item_codes:
        return {}

    bin_rows = frappe.db.sql(
        """
        SELECT b.item_code, b.actual_qty, b.reserved_qty, b.ordered_qty
        FROM `tabBin` b JOIN `tabWarehouse` w ON w.name=b.warehouse
        WHERE w.company=%s AND w.is_group=0 AND b.item_code IN %s
        """
        + (" FOR UPDATE" if lock else ""),
        (company, tuple(item_codes)),
        as_dict=True,
    )
    bin_totals: dict[str, dict[str, float]] = {}
    for row in bin_rows:
        code = str(row.get("item_code") or "")
        bucket = bin_totals.setdefault(
            code, {"actual_qty": 0.0, "reserved_qty": 0.0, "ordered_qty": 0.0}
        )
        bucket["actual_qty"] += flt(row.get("actual_qty"))
        bucket["reserved_qty"] += flt(row.get("reserved_qty"))
        bucket["ordered_qty"] += flt(row.get("ordered_qty"))

    # Use net accepted receipts, including returns, in stock units. Completed POs
    # disappear from the open supply query but still own their received inventory.
    for child, parent, link, extra in (
        ("Purchase Receipt Item", "Purchase Receipt", "purchase_order_item", ""),
        ("Purchase Invoice Item", "Purchase Invoice", "po_detail", "AND voucher.update_stock=1"),
    ):
        movements = frappe.db.sql(
            f"""SELECT line.item_code, line.stock_qty
                FROM `tab{child}` line
                JOIN `tab{parent}` voucher ON voucher.name=line.parent
                JOIN `tabPurchase Order Item` poi ON poi.name=line.{link}
                JOIN `tabPurchase Order` po ON po.name=poi.parent
                LEFT JOIN `tabMaterial Request` mr ON mr.name=poi.material_request
                JOIN `tabSO Line Tracker` t ON t.name=COALESCE(
                    NULLIF(poi.epower_so_line_tracker,''),NULLIF(po.epower_so_line_tracker,''),
                    mr.epower_so_line_tracker)
                WHERE voucher.docstatus=1 AND voucher.company=%s AND po.docstatus=1
                  AND t.current_stage!=%s AND t.name!=%s AND line.item_code IN %s
                  {extra}"""
            + (" FOR UPDATE" if lock else ""),
            (company, STAGE_CANCELLED, exclude_tracker, tuple(item_codes)),
        )
        for code, stock_qty in movements:
            if code in bin_totals:
                bin_totals[code]["reserved_qty"] += flt(stock_qty)

    po_rows = frappe.db.sql(
        """
        SELECT
            po.name AS purchase_order,
            poi.name AS purchase_order_item,
            poi.item_code,
            poi.stock_qty,
            poi.qty,
            poi.conversion_factor,
            poi.received_qty,
            COALESCE(poi.schedule_date, po.schedule_date) AS schedule_date
        FROM `tabPurchase Order Item` poi
        INNER JOIN `tabPurchase Order` po ON po.name = poi.parent
        LEFT JOIN `tabMaterial Request` mr ON mr.name = poi.material_request
        WHERE po.docstatus = 1
          AND po.company = %(company)s
          AND po.status NOT IN ('Closed', 'Cancelled', 'Completed')
          AND poi.item_code IN %(item_codes)s
          AND IFNULL(poi.received_qty, 0) < IFNULL(poi.qty, 0)
          AND IFNULL(poi.epower_so_line_tracker, '') = ''
          AND IFNULL(po.epower_so_line_tracker, '') = ''
          AND IFNULL(mr.epower_so_line_tracker, '') = ''
        """
        + (" FOR UPDATE" if lock else ""),
        {"company": company, "item_codes": tuple(item_codes)},
        as_dict=True,
    )

    po_lines_by_item: dict[str, list[OpenPOLineInput]] = {}
    for row in po_rows:
        code = str(row.get("item_code") or "")
        factor = flt(row.get("conversion_factor")) or 1.0
        remaining_qty = max(0.0, flt(row.get("qty")) - flt(row.get("received_qty")))
        remaining_stock_qty = round(remaining_qty * factor, 6)
        if remaining_stock_qty <= 0:
            continue
        po_lines_by_item.setdefault(code, []).append(
            OpenPOLineInput(
                item_code=code,
                remaining_stock_qty=remaining_stock_qty,
                schedule_date=row.get("schedule_date"),
                purchase_order=str(row.get("purchase_order") or ""),
                purchase_order_item=str(row.get("purchase_order_item") or ""),
            )
        )

    existing_allocs = _fetch_existing_allocations(
        item_codes, company, exclude_tracker=exclude_tracker, lock=lock
    )

    supplies: dict[str, InventorySupplyInput] = {}
    for code in item_codes:
        totals = bin_totals.get(code, {"actual_qty": 0.0, "reserved_qty": 0.0, "ordered_qty": 0.0})
        req_date = required_dates_by_item[code]
        supplies[code] = summarize_on_time_supply(
            item_code=code,
            bin_actual_qty=totals["actual_qty"],
            bin_reserved_qty=totals["reserved_qty"],
            bin_ordered_qty=totals["ordered_qty"],
            open_po_lines=po_lines_by_item.get(code, []),
            required_date=req_date,
            existing_allocation=existing_allocs.get(code),
            has_po_breakdown=True,
        )
    return supplies


def _resolve_so_stock_demand(tracker: Any, bom: Any) -> tuple[float, float, float | None, float]:
    soi_name = str(tracker.get("sales_order_item") or "").strip()
    soi_vals = (
        frappe.db.get_value(
            "Sales Order Item",
            soi_name,
            ["qty", "uom", "stock_qty", "stock_uom", "conversion_factor"],
            as_dict=True,
        )
        if soi_name and frappe.db.exists("Sales Order Item", soi_name)
        else None
    )
    item_code = str(tracker.get("item_code") or "")
    item_stock_uom = (
        str(frappe.db.get_value("Item", item_code, "stock_uom") or "")
        if item_code and frappe.db.exists("Item", item_code)
        else ""
    )
    so_qty = flt((soi_vals or {}).get("qty") or tracker.get("qty") or 0)
    so_uom = str((soi_vals or {}).get("uom") or tracker.get("uom") or item_stock_uom or "").strip()
    so_stock_uom = str(
        (soi_vals or {}).get("stock_uom") or tracker.get("stock_uom") or item_stock_uom or so_uom
    ).strip()
    so_factor = flt(
        (soi_vals or {}).get("conversion_factor") or tracker.get("conversion_factor") or 0
    )
    if so_factor <= 0:
        if not so_uom or not so_stock_uom or so_uom == so_stock_uom:
            so_factor = 1.0
        else:
            so_factor = _lookup_item_uom_factor(item_code, so_uom, so_stock_uom)
            if so_factor <= 0:
                frappe.throw(
                    _("成品 {0} 销售单位 {1} 与库存单位 {2} 缺少有效的换算系数").format(
                        item_code, so_uom, so_stock_uom
                    ),
                    frappe.ValidationError,
                )
    so_stock_qty_raw = flt((soi_vals or {}).get("stock_qty") or tracker.get("stock_qty") or 0)
    so_stock_qty = so_stock_qty_raw if so_stock_qty_raw > 0 else None

    bom_uom = str(bom.get("uom") or item_stock_uom or "").strip()
    bom_factor = 1.0
    if bom_uom and item_stock_uom and bom_uom != item_stock_uom:
        bom_factor = _lookup_item_uom_factor(item_code, bom_uom, item_stock_uom)
    return so_qty, so_factor, so_stock_qty, bom_factor


def _compute_live_shortage_for_tracker(
    tracker: Any,
    required_date: str | None = None,
    item_required_dates: str | dict[str, Any] | None = None,
    *,
    lock: bool = False,
) -> tuple[Any, date, Any]:
    active_bom = str(tracker.get("active_bom") or "")
    if not active_bom or not frappe.db.exists("BOM", active_bom):
        frappe.throw(_("关联物料清单（BOM）尚未建立或不存在"), frappe.ValidationError)

    bom = frappe.get_doc("BOM", active_bom)
    effective_date = resolve_required_date(required_date, tracker.get("delivery_date"))
    item_date_overrides = _parse_json_mapping(item_required_dates)
    snapshots = bom_items_to_snapshots(bom)
    item_codes = sorted({s.item_code.strip() for s in snapshots if s.item_code.strip()})
    req_dates_by_item = {
        code: resolve_required_date(item_date_overrides.get(code), effective_date)
        for code in item_codes
    }
    company, _currency = _resolve_company_and_currency(tracker)
    supplies = _fetch_supplies_for_items(
        item_codes,
        company,
        req_dates_by_item,
        exclude_tracker=str(tracker.name or ""),
        lock=lock,
    )
    so_qty, so_factor, so_stock_qty, bom_factor = _resolve_so_stock_demand(tracker, bom)

    plan = compute_net_shortage_plan(
        so_qty=so_qty,
        so_conversion_factor=so_factor,
        so_stock_qty=so_stock_qty,
        bom_qty=float(bom.get("quantity") or 1.0),
        bom_conversion_factor=bom_factor,
        bom_items=snapshots,
        supplies_by_item=supplies,
        required_date=effective_date,
        item_required_dates=item_date_overrides,
    )
    return bom, effective_date, plan


def _serialize_shortage_line(line: Any) -> dict[str, Any]:
    data = asdict(line)
    data["required_date"] = line.required_date.isoformat()
    data["allocated_po_slices"] = [
        {
            **sl,
            "schedule_date": (
                sl["schedule_date"].isoformat()
                if hasattr(sl.get("schedule_date"), "isoformat")
                else str(sl.get("schedule_date") or "")
            ),
        }
        for sl in (data.get("allocated_po_slices") or [])
    ]
    return data


def _fetch_historical_prices(item_code: str, limit: int = 5) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    po_rows = frappe.db.sql(
        """
        SELECT
            po.name AS reference,
            po.supplier AS supplier,
            poi.rate AS rate,
            po.currency AS currency,
            po.transaction_date AS tx_date
        FROM `tabPurchase Order Item` poi
        INNER JOIN `tabPurchase Order` po ON po.name = poi.parent
        WHERE po.docstatus = 1
          AND poi.item_code = %(item_code)s
          AND IFNULL(poi.rate, 0) > 0
        ORDER BY po.transaction_date DESC, poi.creation DESC
        LIMIT %(limit)s
        """,
        {"item_code": item_code, "limit": limit},
        as_dict=True,
    )
    for row in po_rows:
        refs.append(
            {
                "source": "历史采购订单",
                "reference": str(row.get("reference") or ""),
                "supplier": str(row.get("supplier") or ""),
                "rate": float(row.get("rate") or 0),
                "currency": str(row.get("currency") or ""),
                "date": str(row.get("tx_date") or ""),
            }
        )

    ip_rows = frappe.get_all(
        "Item Price",
        filters={"item_code": item_code, "buying": 1, "price_list_rate": [">", 0]},
        fields=["name", "supplier", "price_list_rate", "currency", "valid_from", "modified"],
        order_by="modified desc",
        limit_page_length=limit,
    )
    for row in ip_rows:
        refs.append(
            {
                "source": "采购价目表",
                "reference": str(row.get("name") or ""),
                "supplier": str(row.get("supplier") or ""),
                "rate": float(row.get("price_list_rate") or 0),
                "currency": str(row.get("currency") or ""),
                "date": str(row.get("valid_from") or row.get("modified") or "")[:10],
            }
        )
    return refs[:limit]


def _upsert_buying_item_price(
    *,
    item_code: str,
    supplier: str,
    unit_price: float,
    uom: str,
    price_list: str,
    currency: str,
) -> str:
    filters: dict[str, Any] = {
        "item_code": item_code,
        "price_list": price_list,
        "supplier": supplier,
        "buying": 1,
    }
    if uom:
        filters["uom"] = uom

    today = nowdate()
    existing_name = frappe.db.get_value("Item Price", filters, "name")
    if existing_name:
        ip_doc = frappe.get_doc("Item Price", existing_name)
        ip_doc.price_list_rate = unit_price
        ip_doc.currency = currency
        if not ip_doc.get("valid_from") or getdate(ip_doc.valid_from) > getdate(today):
            ip_doc.valid_from = today
        if ip_doc.get("valid_upto") and getdate(ip_doc.valid_upto) < getdate(today):
            ip_doc.valid_upto = None
        ip_doc.save(ignore_permissions=True)
        return str(ip_doc.name)

    ip_doc = frappe.get_doc(
        {
            "doctype": "Item Price",
            "item_code": item_code,
            "price_list": price_list,
            "buying": 1,
            "selling": 0,
            "supplier": supplier,
            "uom": uom or None,
            "currency": currency,
            "price_list_rate": unit_price,
            "valid_from": today,
        }
    )
    ip_doc.insert(ignore_permissions=True)
    return str(ip_doc.name)


@frappe.whitelist()
def preview_net_shortage(
    tracker_name: str,
    required_date: str | None = None,
    item_required_dates: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Preview net shortage computation against live ERPNext Bin & open PO supply."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_access_tracker_view(roles, user=user):
        frappe.throw(_("无权查看物料净缺口核算"), frappe.PermissionError)

    tracker = get_tracker_or_throw(tracker_name)
    try:
        bom, effective_date, plan = _compute_live_shortage_for_tracker(
            tracker,
            required_date=required_date,
            item_required_dates=item_required_dates,
        )
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)

    payload: dict[str, Any] = {
        "tracker": tracker.name,
        "bom": bom.name,
        "required_date": effective_date.isoformat(),
        "is_materials_ready": plan.is_materials_ready,
        "lines": [_serialize_shortage_line(line) for line in plan.lines],
        "shortage_lines": [_serialize_shortage_line(line) for line in plan.shortage_lines],
    }
    return strip_sensitive_purchasing_fields(payload, roles=roles, user=user)


def _persist_supply_allocations(
    *,
    tracker: Any,
    company: str,
    plan: Any,
    material_request: str | None,
) -> None:
    if not frappe.db.exists("DocType", "SO Supply Allocation"):
        frappe.throw(_("请先迁移库存占用表"), frappe.ValidationError)
    for line in plan.lines:
        if float(line.allocated_stock_qty) <= 0 and float(line.allocated_on_time_po_qty) <= 0:
            continue
        po_details = [
            {
                "purchase_order": sl.purchase_order,
                "purchase_order_item": sl.purchase_order_item,
                "qty": float(sl.qty),
                "schedule_date": sl.schedule_date.isoformat() if sl.schedule_date else "",
            }
            for sl in (line.allocated_po_slices or ())
        ]
        frappe.get_doc(
            {
                "doctype": "SO Supply Allocation",
                "so_line_tracker": tracker.name,
                "sales_order": tracker.sales_order,
                "company": company,
                "item_code": line.item_code,
                "uom": line.uom,
                "required_date": line.required_date.isoformat(),
                "gross_qty": float(line.gross_qty),
                "allocated_stock_qty": float(line.allocated_stock_qty),
                "allocated_po_qty": float(line.allocated_on_time_po_qty),
                "allocated_po_details": json.dumps(po_details, ensure_ascii=False),
                "net_shortage_qty": float(line.net_shortage),
                "material_request": material_request or "",
                "status": "已占用",
            }
        ).insert(ignore_permissions=True)


@frappe.whitelist()
def generate_pr_for_tracker(
    tracker_name: str,
    required_date: str | None = None,
    item_required_dates: str | dict[str, Any] | None = None,
    replace_material_request: str | None = None,
) -> dict[str, Any]:
    """Compute net shortage from native Bin/PO and submit Material Request (or mark ready)."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_generate_pr(roles, user=user):
        frappe.throw(_("仅计划员或系统管理员可生成采购请购单（PR）"), frappe.PermissionError)

    tracker = get_tracker_or_throw(tracker_name)
    tracker = frappe.get_doc("SO Line Tracker", tracker.name, for_update=True)
    if replace_material_request:
        if tracker.material_request != replace_material_request or not has_lost_supply(
            replace_material_request
        ):
            frappe.throw(_("原请购单已改变或未失效，请刷新追踪行"))
        if _mr_has_existing_active_po(replace_material_request):
            frappe.throw(_("请先撤销原请购单的关联采购订单和草稿，再重新核算"))
        # Explicit planner confirmation only. Reversal and replacement share the HTTP
        # transaction so failed regeneration cannot leave the old request cancelled.
        old = frappe.get_doc("Material Request", replace_material_request, for_update=True)
        if old.epower_so_line_tracker != tracker.name or old.docstatus != 1:
            frappe.throw(_("原请购单与追踪行不匹配"))
        old.cancel()
        tracker = frappe.get_doc("SO Line Tracker", tracker.name, for_update=True)
    active_bom = str(tracker.get("active_bom") or "")
    if active_bom and frappe.db.exists("BOM", active_bom):
        bom_for_lock = frappe.get_doc("BOM", active_bom)
        lock_codes = sorted(
            {
                str(r.get("item_code") or "").strip()
                for r in (bom_for_lock.get("items") or [])
                if str(r.get("item_code") or "").strip()
            }
        )
        if lock_codes:
            frappe.db.sql(
                "SELECT name FROM `tabItem` WHERE name IN %(codes)s ORDER BY name FOR UPDATE",
                {"codes": tuple(lock_codes)},
            )

    bom_docstatus = (
        int(frappe.db.get_value("BOM", active_bom, "docstatus") or 0)
        if active_bom and frappe.db.exists("BOM", active_bom)
        else 0
    )
    try:
        validate_pr_generation_prerequisites(
            current_stage=str(tracker.get("current_stage") or ""),
            bom_review_status=str(tracker.get("bom_review_status") or ""),
            active_bom=active_bom,
            bom_docstatus=bom_docstatus,
            existing_material_request=str(tracker.get("material_request") or ""),
        )
        bom, effective_date, plan = _compute_live_shortage_for_tracker(
            tracker,
            required_date=required_date,
            lock=True,
            item_required_dates=item_required_dates,
        )
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)

    now = now_datetime()
    actor_role = resolve_actor_role(user, preferred_role="计划员")
    company, _currency = _resolve_company_and_currency(tracker)

    if plan.is_materials_ready:
        _persist_supply_allocations(
            tracker=tracker,
            company=company,
            plan=plan,
            material_request=None,
        )
        updates, history = build_materials_ready_tracker_update(
            current_stage=str(tracker.get("current_stage") or ""),
            bom_name=bom.name,
            actor=user,
            actor_role=actor_role,
            now=now,
        )
        apply_tracker_transition(tracker, updates, history)
        tracker.save(ignore_permissions=True)
        publish_tracker_update(tracker.name)
        return {
            "tracker": tracker.name,
            "materials_ready": True,
            "material_request": None,
            "required_date": effective_date.isoformat(),
            "current_stage": tracker.current_stage,
            "pricing_status": tracker.pricing_status,
            "lines": [_serialize_shortage_line(line) for line in plan.lines],
            "shortage_lines": [],
        }

    warehouse = _resolve_default_warehouse(tracker, company)

    mr_items: list[dict[str, Any]] = []
    for line in plan.shortage_lines:
        mr_items.append(
            {
                "item_code": line.item_code,
                "item_name": line.item_name,
                "qty": line.net_shortage,
                "uom": line.uom,
                "stock_uom": line.uom,
                "conversion_factor": 1.0,
                "schedule_date": line.required_date.isoformat(),
                "warehouse": warehouse,
                "sales_order": tracker.sales_order,
                "epower_gross_qty": line.gross_qty,
                "epower_available_qty": line.available_qty,
                "epower_on_time_ordered_qty": line.on_time_ordered_qty,
            }
        )

    mr = frappe.get_doc(
        {
            "doctype": "Material Request",
            "material_request_type": "Purchase",
            "company": company,
            "transaction_date": nowdate(),
            "schedule_date": effective_date.isoformat(),
            "epower_so_line_tracker": tracker.name,
            "epower_source_bom": bom.name,
            "items": mr_items,
        }
    )
    mr.insert()
    mr.submit()

    _persist_supply_allocations(
        tracker=tracker,
        company=company,
        plan=plan,
        material_request=mr.name,
    )

    readiness = evaluate_pr_pricing_readiness(build_pr_pricing_states(mr, tracker.name))
    updates, history = build_pr_created_tracker_update(
        current_stage=str(tracker.get("current_stage") or ""),
        material_request=mr.name,
        required_date=effective_date,
        shortage_count=len(plan.shortage_lines),
        blocking_reason=readiness.blocking_reason,
        actor=user,
        actor_role=actor_role,
        now=now,
    )
    apply_tracker_transition(tracker, updates, history)
    tracker.save(ignore_permissions=True)
    publish_tracker_update(tracker.name)

    return {
        "tracker": tracker.name,
        "materials_ready": False,
        "material_request": mr.name,
        "required_date": effective_date.isoformat(),
        "current_stage": tracker.current_stage,
        "pricing_status": tracker.pricing_status,
        "blocking_reason": tracker.blocking_reason,
        "lines": [_serialize_shortage_line(line) for line in plan.lines],
        "shortage_lines": [_serialize_shortage_line(line) for line in plan.shortage_lines],
    }


def _build_procurement_payload(tracker: Any, *, include_history_refs: bool) -> dict[str, Any]:
    mr_name = str(tracker.get("material_request") or "")
    items_payload: list[dict[str, Any]] = []
    mr_schedule_date = ""
    readiness_summary: dict[str, Any] = {
        "is_ready": False,
        "missing_count": 0,
        "blocking_reason": "",
    }

    if mr_name and frappe.db.exists("Material Request", mr_name):
        mr_doc = frappe.get_doc("Material Request", mr_name)
        mr_schedule_date = str(mr_doc.get("schedule_date") or "")
        states = build_pr_pricing_states(mr_doc, tracker.name)
        readiness = evaluate_pr_pricing_readiness(states)
        readiness_summary = {
            "is_ready": readiness.is_ready,
            "missing_count": readiness.missing_count,
            "blocking_reason": readiness.blocking_reason,
        }
        state_by_mri = {s.material_request_item: s for s in states}
        for row in mr_doc.get("items") or []:
            st = state_by_mri.get(str(row.name))
            confirmed_rate = st.confirmed_rate if st else None
            designated_supplier = st.designated_supplier if st else ""
            is_priced = bool(st and evaluate_pr_pricing_readiness([st]).is_ready)
            item_entry: dict[str, Any] = {
                "material_request_item": str(row.name),
                "item_code": str(row.get("item_code") or ""),
                "item_name": str(row.get("item_name") or row.get("item_code") or ""),
                "qty": float(row.get("qty") or 0),
                "uom": str(row.get("uom") or row.get("stock_uom") or "Nos"),
                "schedule_date": str(row.get("schedule_date") or mr_schedule_date),
                "warehouse": str(row.get("warehouse") or ""),
                "gross_qty": float(row.get("epower_gross_qty") or 0),
                "available_qty": float(row.get("epower_available_qty") or 0),
                "on_time_ordered_qty": float(row.get("epower_on_time_ordered_qty") or 0),
                "designated_supplier": designated_supplier,
                "confirmed_rate": confirmed_rate,
                "item_price": str(row.get("epower_item_price") or ""),
                "price_confirmed_by": str(row.get("epower_price_confirmed_by") or ""),
                "price_confirmed_at": row.get("epower_price_confirmed_at"),
                "is_priced": is_priced,
            }
            if include_history_refs:
                item_entry["historical_prices"] = _fetch_historical_prices(
                    str(row.get("item_code") or "")
                )
            items_payload.append(item_entry)

    return {
        "tracker": tracker.name,
        "sales_order": tracker.sales_order,
        "item_code": tracker.item_code,
        "current_stage": tracker.current_stage,
        "pricing_status": tracker.pricing_status,
        "blocking_reason": tracker.blocking_reason or "",
        "material_request": mr_name,
        "schedule_date": mr_schedule_date,
        "currency": _resolve_company_and_currency(tracker)[1],
        "readiness": readiness_summary,
        "items": items_payload,
        "purchase_orders": query_linked_pos_for_tracker(tracker.name, mr_name),
    }


@frappe.whitelist()
def get_procurement_detail(tracker_name: str) -> dict[str, Any]:
    """Return PR/PO procurement summary for a tracker with strict non-purchasing redaction."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_access_tracker_view(roles, user=user):
        frappe.throw(_("无权查看采购协同详情"), frappe.PermissionError)

    tracker = get_tracker_or_throw(tracker_name)
    can_see_prices = can_view_purchase_pricing(roles, user=user)
    payload = _build_procurement_payload(tracker, include_history_refs=can_see_prices)
    return strip_sensitive_purchasing_fields(payload, roles=roles, user=user)


@frappe.whitelist()
def get_pr_pricing_workbench(tracker_name: str) -> dict[str, Any]:
    """Return sourcing pricing workbench data (historical prices strictly read-only reference)."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_view_purchase_pricing(roles, user=user):
        frappe.throw(_("仅采购岗位或系统管理员可访问采购单价工作台"), frappe.PermissionError)

    tracker = get_tracker_or_throw(tracker_name)
    return _build_procurement_payload(tracker, include_history_refs=True)


@frappe.whitelist()
def record_pr_item_pricing(
    tracker_name: str,
    items: str | list[dict[str, Any]],
) -> dict[str, Any]:
    """Record confirmed buying Item Price & designated supplier for PR shortage rows."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_record_purchase_pricing(roles, user=user):
        frappe.throw(_("仅开发采购或系统管理员可录入采购单价与供应商"), frappe.PermissionError)

    tracker = get_tracker_or_throw(tracker_name)
    mr_name = str(tracker.get("material_request") or "").strip()
    if not mr_name or not frappe.db.exists("Material Request", mr_name):
        frappe.throw(_("当前订单行尚未生成采购请购单（PR）"), frappe.ValidationError)

    mr_doc = frappe.get_doc("Material Request", mr_name)
    if mr_doc.docstatus != 1:
        frappe.throw(_("仅已提交的采购请购单（PR）可录入采购单价"), frappe.ValidationError)

    require_current_supply(mr_name)
    parsed_entries = _parse_json_list(items)
    if not parsed_entries:
        frappe.throw(_("请至少录入一条缺口物料的采购单价与供应商"), frappe.ValidationError)

    mr_rows_by_name = {str(row.name): row for row in (mr_doc.get("items") or [])}
    mr_rows_by_code = {str(row.get("item_code") or ""): row for row in (mr_doc.get("items") or [])}
    pr_item_codes = list(mr_rows_by_code.keys())

    company, currency = _resolve_company_and_currency(tracker)
    for entry in parsed_entries:
        if not isinstance(entry, dict) or entry.get("currency") != currency:
            frappe.throw(
                _("报价币种必须与采购币种 {0} 一致，请重新核价").format(currency),
                frappe.ValidationError,
            )
    price_list = _resolve_buying_price_list(currency)
    now = now_datetime()

    updated_summaries: list[str] = []
    for raw_entry in parsed_entries:
        entry = dict(raw_entry)
        mri_name = str(entry.get("material_request_item") or "").strip()
        target_row = mr_rows_by_name.get(mri_name) if mri_name else None
        fallback_code = target_row.item_code if target_row is not None else ""
        item_code = str(entry.get("item_code") or fallback_code).strip()
        if target_row is None:
            target_row = mr_rows_by_code.get(item_code)

        raw_price = entry.get("unit_price")
        if raw_price in (None, ""):
            raw_price = entry.get("confirmed_rate")
        parsed_price: float | None
        if raw_price in (None, ""):
            parsed_price = None
        else:
            try:
                parsed_price = float(raw_price)
            except (TypeError, ValueError):
                parsed_price = None

        raw_supplier = str(entry.get("supplier") or entry.get("designated_supplier") or "").strip()
        try:
            valid_price, valid_supplier = validate_pricing_entry(
                item_code=item_code,
                pr_item_codes=pr_item_codes,
                unit_price=parsed_price,
                supplier=raw_supplier,
                current_stage=str(tracker.get("current_stage") or ""),
            )
        except ValueError as exc:
            frappe.throw(_(str(exc)), frappe.ValidationError)

        if target_row is None:
            frappe.throw(_("未找到对应的请购明细行: {0}").format(item_code), frappe.ValidationError)
        assert target_row is not None

        if not frappe.db.exists("Supplier", valid_supplier):
            frappe.throw(_("供应商不存在: {0}").format(valid_supplier), frappe.ValidationError)
        if frappe.db.get_value("Supplier", valid_supplier, "disabled"):
            frappe.throw(_("供应商已停用: {0}").format(valid_supplier), frappe.ValidationError)

        uom = str(target_row.get("uom") or target_row.get("stock_uom") or "Nos")
        item_price_name = _upsert_buying_item_price(
            item_code=item_code,
            supplier=valid_supplier,
            unit_price=valid_price,
            uom=uom,
            price_list=price_list,
            currency=currency,
        )

        frappe.db.set_value(
            "Material Request Item",
            target_row.name,
            {
                "epower_designated_supplier": valid_supplier,
                "epower_confirmed_rate": valid_price,
                "epower_item_price": item_price_name,
                "epower_price_confirmed_by": user,
                "epower_price_confirmed_at": now,
            },
        )
        updated_summaries.append(f"{item_code}（已指定供应商：{valid_supplier}，已核定单价）")

    mr_doc.reload()
    readiness = evaluate_pr_pricing_readiness(build_pr_pricing_states(mr_doc, tracker.name))
    actor_role = resolve_actor_role(user, preferred_role="开发采购")
    updates, history = build_pricing_updated_tracker_update(
        current_stage=str(tracker.get("current_stage") or ""),
        readiness=readiness,
        updated_items_summary="；".join(updated_summaries),
        actor=user,
        actor_role=actor_role,
        now=now,
    )
    apply_tracker_transition(tracker, updates, history)
    tracker.save(ignore_permissions=True)
    publish_tracker_update(tracker.name)

    return {
        "tracker": tracker.name,
        "material_request": mr_doc.name,
        "current_stage": tracker.current_stage,
        "pricing_status": tracker.pricing_status,
        "is_ready": readiness.is_ready,
        "missing_count": readiness.missing_count,
        "blocking_reason": tracker.blocking_reason or "",
    }


def _mr_has_existing_active_po(mr_name: str) -> list[str]:
    mr_items = frappe.get_all(
        "Material Request Item",
        filters={"parent": mr_name, "parenttype": "Material Request"},
        pluck="name",
    )
    if not mr_items:
        return []
    return list(
        dict.fromkeys(
            frappe.get_all(
                "Purchase Order Item",
                filters={
                    "material_request_item": ["in", mr_items],
                    "docstatus": ["in", [0, 1]],
                },
                pluck="parent",
            )
        )
    )


@frappe.whitelist()
def convert_pr_to_purchase_orders(
    tracker_name: str | None = None,
    tracker_names: str | list[str] | None = None,
) -> dict[str, Any]:
    """Validate pricing hard gate and split/merge PR shortage lines into Draft POs by supplier."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_execute_purchase_order(roles, user=user):
        frappe.throw(_("仅执行采购或系统管理员可执行采购转单"), frappe.PermissionError)

    raw_names: list[str] = []
    if tracker_name:
        raw_names.append(str(tracker_name).strip())
    for item in _parse_json_list(tracker_names):
        cleaned = str(item).strip()
        if cleaned:
            raw_names.append(cleaned)
    unique_names = list(dict.fromkeys(raw_names))
    if not unique_names:
        frappe.throw(_("请至少指定一条销售订单行追踪记录"), frappe.ValidationError)

    trackers: list[Any] = []
    all_states: list[PRLinePricingState] = []
    mr_names: list[str] = []
    company = ""
    currency = "CNY"

    for name in unique_names:
        tracker = get_tracker_or_throw(name)
        stage = str(tracker.get("current_stage") or "")
        if stage in (STAGE_CANCELLED, STAGE_MATERIALS_READY, STAGE_PO_COMPLETED):
            frappe.throw(
                _("追踪记录 {0} 当前阶段为「{1}」，不可再执行采购拆单").format(name, stage),
                frappe.ValidationError,
            )
        mr_name = str(tracker.get("material_request") or "").strip()
        if not mr_name or not frappe.db.exists("Material Request", mr_name):
            mr_missing_err = _("追踪记录 {0} 尚未生成采购请购单（PR）").format(name)
            frappe.throw(mr_missing_err, frappe.ValidationError)
        mr_doc = frappe.get_doc("Material Request", mr_name)
        if mr_doc.docstatus != 1:
            frappe.throw(_("采购请购单 {0} 尚未提交").format(mr_name), frappe.ValidationError)

        require_current_supply(mr_name)
        existing_pos = _mr_has_existing_active_po(mr_name)
        uncovered_by_mri = get_uncovered_mr_item_quantities(mr_name, include_draft_pos=True)
        if existing_pos and not uncovered_by_mri:
            frappe.throw(
                _("采购请购单 {0} 已关联有效采购订单：{1}，不可重复拆单").format(
                    mr_name, ", ".join(existing_pos)
                ),
                frappe.ValidationError,
            )

        row_company, row_currency = _resolve_company_and_currency(tracker)
        if not company:
            company, currency = row_company, row_currency
        elif row_company != company or row_currency != currency:
            frappe.throw(
                _("合并转单的销售订单行必须属于同一公司与币种（{0} / {1}）").format(
                    company, currency
                ),
                frappe.ValidationError,
            )
        trackers.append(tracker)
        mr_names.append(mr_name)
        for st in build_pr_pricing_states(mr_doc, tracker.name):
            if existing_pos and st.material_request_item not in uncovered_by_mri:
                continue
            if st.material_request_item in uncovered_by_mri:
                rem_qty = uncovered_by_mri[st.material_request_item]
                if abs(rem_qty - st.qty) > 1e-6:
                    st = PRLinePricingState(**{**st.__dict__, "qty": rem_qty})
            all_states.append(st)

    readiness = evaluate_pr_pricing_readiness(all_states)
    actor_role = resolve_actor_role(user, preferred_role="执行采购")
    now = now_datetime()

    if not readiness.is_ready:
        blocked = []
        for tracker in trackers:
            mr_doc = frappe.get_doc("Material Request", tracker.material_request)
            local_readiness = evaluate_pr_pricing_readiness(
                build_pr_pricing_states(mr_doc, tracker.name)
            )
            if not local_readiness.is_ready:
                blocked.append(tracker.name)
        # Commit in an after-rollback callback clears the remaining callback queue.
        # Persist the whole blocked batch in a single callback.
        _record_po_gate_block_on_trackers(
            blocked, reason=readiness.blocking_reason, actor=user, actor_role=actor_role
        )
        frappe.throw(_(readiness.blocking_reason), frappe.ValidationError)

    planned_pos = plan_purchase_orders_by_supplier(all_states)
    buying_price_list = _resolve_buying_price_list(currency)

    created_pos: list[dict[str, Any]] = []
    pos_by_tracker: dict[str, list[str]] = {t.name: [] for t in trackers}

    for plan in planned_pos:
        plan_trackers = list(
            dict.fromkeys(item.tracker_name for item in plan.items if item.tracker_name)
        )
        plan_mrs = list(
            dict.fromkeys(item.material_request for item in plan.items if item.material_request)
        )
        po_doc = frappe.get_doc(
            {
                "doctype": "Purchase Order",
                "supplier": plan.supplier,
                "company": company,
                "currency": currency,
                "buying_price_list": buying_price_list,
                "transaction_date": nowdate(),
                "schedule_date": plan.schedule_date.isoformat(),
                "ignore_pricing_rule": 1,
                "epower_so_line_tracker": plan_trackers[0] if len(plan_trackers) == 1 else "",
                "epower_source_material_request": plan_mrs[0] if len(plan_mrs) == 1 else "",
                "items": [
                    {
                        "item_code": item.item_code,
                        "item_name": item.item_name,
                        "qty": item.qty,
                        "uom": item.uom,
                        "stock_uom": item.uom,
                        "conversion_factor": 1.0,
                        "rate": item.rate,
                        "price_list_rate": item.rate,
                        "schedule_date": item.schedule_date.isoformat(),
                        "warehouse": item.warehouse,
                        "material_request": item.material_request,
                        "material_request_item": item.material_request_item,
                        "epower_so_line_tracker": item.tracker_name,
                    }
                    for item in plan.items
                ],
            }
        )
        po_doc.insert()
        for t_name in plan_trackers:
            pos_by_tracker.setdefault(t_name, []).append(po_doc.name)
        created_pos.append(
            {
                "name": po_doc.name,
                "supplier": po_doc.supplier,
                "schedule_date": str(po_doc.schedule_date),
                "item_count": len(po_doc.items),
                "grand_total": float(po_doc.grand_total or 0),
                "docstatus": int(po_doc.docstatus),
            }
        )

    updated_trackers: list[dict[str, Any]] = []
    for tracker in trackers:
        existing_csv = [
            part.strip()
            for part in str(tracker.get("linked_purchase_orders") or "").split(",")
            if part.strip()
        ]
        new_for_tracker = pos_by_tracker.get(tracker.name, [])
        updates, history = build_po_drafts_created_tracker_update(
            current_stage=str(tracker.get("current_stage") or ""),
            existing_pos=existing_csv,
            new_pos=new_for_tracker,
            actor=user,
            actor_role=actor_role,
            now=now,
        )
        apply_tracker_transition(tracker, updates, history)
        tracker.save(ignore_permissions=True)
        publish_tracker_update(tracker.name)
        updated_trackers.append(
            {
                "tracker": tracker.name,
                "current_stage": tracker.current_stage,
                "linked_purchase_orders": tracker.linked_purchase_orders,
            }
        )

    return {
        "purchase_orders": created_pos,
        "trackers": updated_trackers,
    }


def _submit_purchase_orders_impl(po_names: str | list[str]) -> dict[str, Any]:
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_execute_purchase_order(roles, user=user):
        frappe.throw(_("仅执行采购或系统管理员可提交采购订单（PO）"), frappe.PermissionError)

    names = [str(n).strip() for n in _parse_json_list(po_names) if str(n).strip()]
    names = list(dict.fromkeys(names))
    if not names:
        frappe.throw(_("请指定至少一张待提交的采购订单（PO）"), frappe.ValidationError)

    submitted: list[dict[str, Any]] = []
    for po_name in names:
        if not frappe.db.exists("Purchase Order", po_name):
            frappe.throw(_("未找到采购订单（PO）: {0}").format(po_name), frappe.DoesNotExistError)
        po_doc = frappe.get_doc("Purchase Order", po_name)
        if po_doc.docstatus != 0:
            not_draft_err = _("采购订单 {0} 状态不是草稿，不可重复提交").format(po_name)
            frappe.throw(not_draft_err, frappe.ValidationError)
        po_doc.flags.mute_emails = True
        po_doc.submit()
        submitted.append(
            {
                "name": po_doc.name,
                "supplier": po_doc.supplier,
                "docstatus": int(po_doc.docstatus),
                "status": str(po_doc.status or ""),
                "grand_total": float(po_doc.grand_total or 0),
            }
        )

    return {"submitted_purchase_orders": submitted}


@frappe.whitelist()
def submit_purchase_order(po_name: str) -> dict[str, Any]:
    """Formally submit a single Purchase Order inside ERPNext without sending supplier emails."""
    return _submit_purchase_orders_impl([po_name])


@frappe.whitelist()
def submit_purchase_orders(po_names: str | list[str]) -> dict[str, Any]:
    """Formally submit one or more Draft Purchase Orders with hard pricing/supplier gate."""
    return _submit_purchase_orders_impl(po_names)
