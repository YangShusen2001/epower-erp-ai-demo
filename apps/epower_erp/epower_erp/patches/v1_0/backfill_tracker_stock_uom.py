from __future__ import annotations

import frappe
from frappe.utils import flt


def _lookup_item_uom_factor(item_code: str, uom: str, stock_uom: str) -> float:
    if not uom or not stock_uom or uom == stock_uom:
        return 1.0
    factor = frappe.db.get_value(
        "UOM Conversion Detail",
        {"parent": item_code, "parenttype": "Item", "uom": uom},
        "conversion_factor",
    )
    if factor and flt(factor) > 0:
        return float(flt(factor))
    global_factor = frappe.db.get_value(
        "UOM Conversion Factor",
        {"from_uom": uom, "to_uom": stock_uom},
        "value",
    )
    if global_factor and flt(global_factor) > 0:
        return float(flt(global_factor))
    return 0.0


def execute() -> None:
    """Idempotently backfill stock_qty, stock_uom, and conversion_factor on SO Line Trackers."""
    if not frappe.db.exists("DocType", "SO Line Tracker"):
        return
    rows = frappe.get_all(
        "SO Line Tracker",
        fields=[
            "name",
            "sales_order_item",
            "item_code",
            "qty",
            "uom",
            "stock_qty",
            "stock_uom",
            "conversion_factor",
        ],
    )
    for row in rows:
        has_stock_qty = flt(row.get("stock_qty")) > 0
        has_stock_uom = bool(str(row.get("stock_uom") or "").strip())
        has_factor = flt(row.get("conversion_factor")) > 0
        if has_stock_qty and has_stock_uom and has_factor:
            continue

        soi_name = str(row.get("sales_order_item") or "").strip()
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

        item_code = str(row.get("item_code") or "").strip()
        item_stock_uom = (
            str(frappe.db.get_value("Item", item_code, "stock_uom") or "")
            if item_code and frappe.db.exists("Item", item_code)
            else ""
        )
        uom = str((soi_vals or {}).get("uom") or row.get("uom") or item_stock_uom or "")
        stock_uom = str(
            (soi_vals or {}).get("stock_uom") or item_stock_uom or uom or ""
        )
        factor = flt((soi_vals or {}).get("conversion_factor"))
        if factor <= 0:
            factor = _lookup_item_uom_factor(item_code, uom, stock_uom)

        qty_val = flt((soi_vals or {}).get("qty") or row.get("qty") or 0)
        stock_qty = flt((soi_vals or {}).get("stock_qty"))
        if factor <= 0:
            if stock_qty <= 0 or qty_val <= 0:
                continue
            factor = stock_qty / qty_val
        if stock_qty <= 0 and qty_val > 0:
            stock_qty = round(qty_val * factor, 6)

        frappe.db.set_value(
            "SO Line Tracker",
            row["name"],
            {
                "stock_qty": stock_qty,
                "stock_uom": stock_uom,
                "conversion_factor": factor,
            },
            update_modified=False,
        )
