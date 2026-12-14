from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import frappe
from frappe.utils import add_days, get_datetime, now_datetime, nowdate
from frappe.utils.password import update_password

from epower_erp.api.bom_review import (
    approve_bom,
    create_bom_draft_for_tracker,
    reject_bom,
    submit_bom_for_review,
)
from epower_erp.api.procurement import (
    convert_pr_to_purchase_orders,
    generate_pr_for_tracker,
    get_pr_pricing_workbench,
    record_pr_item_pricing,
    submit_purchase_orders,
)
from epower_erp.api.rd_workflow import (
    approve_material_release,
    submit_sample_confirmation,
    submit_spec_confirmation,
)
from epower_erp.controllers.reminders import (
    scan_and_dispatch_due_reminders,
    sync_timers_for_tracker,
)
from epower_erp.rules.demo_seed_spec import (
    DEMO_CUSTOMERS,
    DEMO_FG_ITEMS,
    DEMO_HISTORICAL_PRICES,
    DEMO_OPENING_STOCK,
    DEMO_RM_ITEMS,
    DEMO_SO_SCENARIOS,
    DEMO_SUPPLIERS,
    DEMO_USERS,
    DemoItemSpec,
    DemoSOScenarioSpec,
    resolve_demo_password,
)
from epower_erp.setup.install import ensure_base_setup

OPENING_STOCK_TAG = "EPOWER-DEMO-OPENING-STOCK"


def _ensure_tree_leaf(
    doctype: str,
    name_field: str,
    parent_field: str,
    root_name: str,
    leaf_name: str,
) -> str:
    if not frappe.db.exists(doctype, root_name):
        frappe.get_doc(
            {
                "doctype": doctype,
                name_field: root_name,
                "is_group": 1,
            }
        ).insert(ignore_permissions=True)
    if not frappe.db.exists(doctype, leaf_name):
        frappe.get_doc(
            {
                "doctype": doctype,
                name_field: leaf_name,
                parent_field: root_name,
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)
    return leaf_name


def _ensure_company_and_warehouse() -> tuple[str, str, str]:
    if not frappe.db.exists("Warehouse Type", "Transit"):
        frappe.get_doc({"doctype": "Warehouse Type", "name": "Transit"}).insert(
            ignore_permissions=True
        )

    company = str(
        frappe.defaults.get_global_default("company")
        or frappe.db.get_value("Company", {}, "name")
        or ""
    )
    if not company:
        doc = frappe.get_doc(
            {
                "doctype": "Company",
                "company_name": "Epower Hardware Manufacturing",
                "abbr": "EHM",
                "default_currency": "CNY",
                "country": "China",
            }
        )
        doc.insert(ignore_permissions=True)
        company = str(doc.name)
        frappe.db.set_default("company", company)

    currency = str(frappe.db.get_value("Company", company, "default_currency") or "CNY")
    warehouse = str(
        frappe.db.get_value(
            "Warehouse",
            {"company": company, "is_group": 0, "disabled": 0},
            "name",
        )
        or ""
    )
    if not warehouse:
        wh_doc = frappe.get_doc(
            {
                "doctype": "Warehouse",
                "warehouse_name": "Epower Main Stores",
                "company": company,
            }
        )
        wh_doc.insert(ignore_permissions=True)
        warehouse = str(wh_doc.name)
    return company, currency, warehouse


def _ensure_fiscal_years(company: str) -> None:
    current_year = int(str(nowdate())[:4])
    for yr in (current_year, current_year + 1):
        yr_str = str(yr)
        start = f"{yr_str}-01-01"
        end = f"{yr_str}-12-31"
        existing = frappe.db.get_value(
            "Fiscal Year",
            {"year_start_date": ["<=", start], "year_end_date": [">=", end]},
            "name",
        )
        if existing:
            fy_doc = frappe.get_doc("Fiscal Year", existing)
            if not any(row.company == company for row in (fy_doc.companies or [])):
                fy_doc.append("companies", {"company": company})
                fy_doc.save(ignore_permissions=True)
            continue
        fy = frappe.get_doc(
            {
                "doctype": "Fiscal Year",
                "year": yr_str,
                "year_start_date": start,
                "year_end_date": end,
                "companies": [{"company": company}],
            }
        )
        fy.insert(ignore_permissions=True)


def _ensure_uoms_and_price_lists(currency: str) -> tuple[str, str]:
    for uom_name in ("Nos", "Kg"):
        if not frappe.db.exists("UOM", uom_name):
            frappe.get_doc({"doctype": "UOM", "uom_name": uom_name}).insert(
                ignore_permissions=True
            )

    selling_pl = str(
        frappe.db.get_value(
            "Price List", {"selling": 1, "enabled": 1, "currency": currency}, "name"
        )
        or ""
    )
    if not selling_pl:
        name = "Standard Selling" if currency == "CNY" else f"Standard Selling ({currency})"
        if not frappe.db.exists("Price List", name):
            frappe.get_doc(
                {
                    "doctype": "Price List",
                    "price_list_name": name,
                    "currency": currency,
                    "selling": 1,
                    "buying": 0,
                    "enabled": 1,
                }
            ).insert(ignore_permissions=True)
        selling_pl = name

    buying_pl = str(
        frappe.db.get_value(
            "Price List", {"buying": 1, "enabled": 1, "currency": currency}, "name"
        )
        or ""
    )
    if not buying_pl:
        name = "Standard Buying" if currency == "CNY" else f"Standard Buying ({currency})"
        if not frappe.db.exists("Price List", name):
            frappe.get_doc(
                {
                    "doctype": "Price List",
                    "price_list_name": name,
                    "currency": currency,
                    "selling": 0,
                    "buying": 1,
                    "enabled": 1,
                }
            ).insert(ignore_permissions=True)
        buying_pl = name

    if not frappe.db.get_single_value("Buying Settings", "buying_price_list"):
        frappe.db.set_single_value("Buying Settings", "buying_price_list", buying_pl)
    return selling_pl, buying_pl


def _ensure_master_data(company: str, currency: str, warehouse: str, buying_pl: str) -> None:
    cust_group = _ensure_tree_leaf(
        "Customer Group",
        "customer_group_name",
        "parent_customer_group",
        "All Customer Groups",
        "中国客户",
    )
    territory = _ensure_tree_leaf(
        "Territory",
        "territory_name",
        "parent_territory",
        "All Territories",
        "中国大陆",
    )
    for cust_name in DEMO_CUSTOMERS:
        if not frappe.db.exists("Customer", cust_name):
            frappe.get_doc(
                {
                    "doctype": "Customer",
                    "customer_name": cust_name,
                    "customer_type": "Company",
                    "customer_group": cust_group,
                    "territory": territory,
                }
            ).insert(ignore_permissions=True)

    sup_group = _ensure_tree_leaf(
        "Supplier Group",
        "supplier_group_name",
        "parent_supplier_group",
        "All Supplier Groups",
        "五金供应链",
    )
    for sup_name in DEMO_SUPPLIERS:
        if not frappe.db.exists("Supplier", sup_name):
            frappe.get_doc(
                {
                    "doctype": "Supplier",
                    "supplier_name": sup_name,
                    "supplier_group": sup_group,
                    "supplier_type": "Company",
                }
            ).insert(ignore_permissions=True)

    item_specs: tuple[DemoItemSpec, ...] = (*DEMO_FG_ITEMS, *DEMO_RM_ITEMS)
    for spec in item_specs:
        group_name = _ensure_tree_leaf(
            "Item Group",
            "item_group_name",
            "parent_item_group",
            "All Item Groups",
            spec.item_group,
        )
        if not frappe.db.exists("Item", spec.item_code):
            frappe.get_doc(
                {
                    "doctype": "Item",
                    "item_code": spec.item_code,
                    "item_name": spec.item_name,
                    "item_group": group_name,
                    "stock_uom": spec.stock_uom,
                    "is_stock_item": 1,
                    "valuation_rate": spec.valuation_rate,
                    "is_sales_item": spec.is_sales_item,
                    "is_purchase_item": spec.is_purchase_item,
                }
            ).insert(ignore_permissions=True)

    # Idempotent opening stock receipt
    has_opening_stock = frappe.db.exists(
        "Stock Entry",
        {"remarks": OPENING_STOCK_TAG, "docstatus": 1},
    )
    if not has_opening_stock:
        stock_adj = frappe.db.get_value(
            "Account",
            {"company": company, "account_type": "Stock Adjustment", "is_group": 0},
            "name",
        ) or frappe.db.get_value("Company", company, "stock_adjustment_account")
        rate_by_code = {spec.item_code: spec.valuation_rate for spec in DEMO_RM_ITEMS}
        se_items = [
            {
                "item_code": item_code,
                "qty": qty,
                "t_warehouse": warehouse,
                "basic_rate": rate_by_code.get(item_code, 10.0),
                **({"expense_account": stock_adj} if stock_adj else {}),
            }
            for item_code, qty in DEMO_OPENING_STOCK.items()
        ]
        se = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "stock_entry_type": "Material Receipt",
                "company": company,
                "posting_date": nowdate(),
                "remarks": OPENING_STOCK_TAG,
                "items": se_items,
            }
        )
        se.insert(ignore_permissions=True)
        se.submit()

    # Historical buying Item Prices (reference prices)
    today = nowdate()
    for item_code, supplier, price_rate, uom in DEMO_HISTORICAL_PRICES:
        existing_ip = frappe.db.exists(
            "Item Price",
            {
                "item_code": item_code,
                "price_list": buying_pl,
                "supplier": supplier,
                "buying": 1,
            },
        )
        if not existing_ip:
            frappe.get_doc(
                {
                    "doctype": "Item Price",
                    "item_code": item_code,
                    "price_list": buying_pl,
                    "buying": 1,
                    "selling": 0,
                    "supplier": supplier,
                    "uom": uom,
                    "currency": currency,
                    "price_list_rate": price_rate,
                    "valid_from": today,
                }
            ).insert(ignore_permissions=True)


def _ensure_demo_users(password: str) -> list[dict[str, str]]:
    created_or_verified: list[dict[str, str]] = []
    for spec in DEMO_USERS:
        if not frappe.db.exists("User", spec.email):
            user_doc = frappe.get_doc(
                {
                    "doctype": "User",
                    "email": spec.email,
                    "first_name": spec.full_name,
                    "enabled": 1,
                    "user_type": "System User",
                    "language": "zh",
                    "send_welcome_email": 0,
                    "new_password": password,
                    "roles": [{"role": spec.role}],
                }
            )
            user_doc.insert(ignore_permissions=True)
        else:
            user_doc = frappe.get_doc("User", spec.email)
            dirty = False
            if not user_doc.enabled:
                user_doc.enabled = 1
                dirty = True
            if user_doc.language != "zh":
                user_doc.language = "zh"
                dirty = True
            existing_roles = {r.role for r in (user_doc.roles or [])}
            if spec.role not in existing_roles:
                user_doc.append("roles", {"role": spec.role})
                dirty = True
            if dirty:
                user_doc.save(ignore_permissions=True)
            update_password(spec.email, password)
        created_or_verified.append({"role": spec.role, "email": spec.email})

    # Populate reminder role routes with demo emails while keeping outbound_enabled=0
    if frappe.db.exists("DocType", "SO Reminder Settings"):
        email_by_role = {u.role: u.email for u in DEMO_USERS}
        settings = frappe.get_single("SO Reminder Settings")
        dirty = False
        for row in settings.get("role_routes") or []:
            demo_email = email_by_role.get(str(row.get("role") or ""))
            if demo_email and not str(row.get("smtp_emails") or "").strip():
                row.smtp_emails = demo_email
                dirty = True
        if dirty:
            settings.save(ignore_permissions=True)

    return created_or_verified


def _role_email(role: str) -> str:
    for spec in DEMO_USERS:
        if spec.role == role:
            return spec.email
    raise ValueError(f"未定义角色演示账号：{role}")


def _progress_scenario(
    scenario: DemoSOScenarioSpec,
    *,
    company: str,
    warehouse: str,
    selling_pl: str,
    currency: str,
    reference_now: datetime,
) -> dict[str, Any]:
    existing_so = frappe.db.get_value(
        "Sales Order",
        {"po_no": scenario.seed_key, "docstatus": 1},
        "name",
    )
    if existing_so:
        tracker_name = str(
            frappe.db.get_value("SO Line Tracker", {"sales_order": existing_so}, "name") or ""
        )
        stage = str(
            frappe.db.get_value("SO Line Tracker", tracker_name, "current_stage") or ""
        )
        return {
            "seed_key": scenario.seed_key,
            "sales_order": str(existing_so),
            "tracker": tracker_name,
            "current_stage": stage,
            "status": "already_exists",
        }

    delivery_date = add_days(nowdate(), scenario.delivery_offset_days)
    frappe.set_user(_role_email("销售跟单"))
    so = frappe.get_doc(
        {
            "doctype": "Sales Order",
            "customer": scenario.customer,
            "company": company,
            "po_no": scenario.seed_key,
            "transaction_date": nowdate(),
            "delivery_date": delivery_date,
            "selling_price_list": selling_pl,
            "items": [
                {
                    "item_code": scenario.item_code,
                    "qty": scenario.qty,
                    "rate": scenario.rate,
                    "delivery_date": delivery_date,
                    "warehouse": warehouse,
                }
            ],
        }
    )
    so.insert()
    so.submit()

    tracker_name = str(
        frappe.db.get_value("SO Line Tracker", {"sales_order": so.name}, "name") or ""
    )
    price_map = {code: (sup, rate) for code, sup, rate, _uom in DEMO_HISTORICAL_PRICES}
    bom_items_payload = [
        {"item_code": line.item_code, "qty": line.qty, "uom": line.uom}
        for line in scenario.bom_items
    ]

    if scenario.target_state == "parallel_waiting":
        frappe.set_user(_role_email("研发工程"))
        submit_spec_confirmation(tracker_name, "图纸尺寸及公差规格已复核通过")
        frappe.set_user(_role_email("结构工程师"))
        create_bom_draft_for_tracker(tracker_name, bom_items_payload)

    elif scenario.target_state == "bom_rejected":
        frappe.set_user(_role_email("研发工程"))
        submit_spec_confirmation(tracker_name, "支架工程规格确认通过")
        frappe.set_user(_role_email("研发项目"))
        submit_sample_confirmation(tracker_name, "打样尺寸与表面处理样板合格")
        frappe.set_user(_role_email("工程文员"))
        approve_material_release(tracker_name, "双确认齐全，物料放行")

        frappe.set_user(_role_email("结构工程师"))
        rejected_payload = [
            {"item_code": line.item_code, "qty": line.qty, "uom": line.uom}
            for line in scenario.rejected_bom_items
        ]
        v1 = create_bom_draft_for_tracker(tracker_name, rejected_payload)
        submit_bom_for_review(v1["bom_name"], "初版结构BOM提交审核")

        frappe.set_user(_role_email("研发主管"))
        reject_bom(v1["bom_name"], scenario.reject_reason)

    elif scenario.target_state in (
        "completed_po",
        "missing_price_gate",
        "urgent_tomorrow_escalated",
    ):
        frappe.set_user(_role_email("研发工程"))
        submit_spec_confirmation(tracker_name, "工程规格与材质要求已确认")
        frappe.set_user(_role_email("研发项目"))
        submit_sample_confirmation(tracker_name, "实物样板测试确认通过")
        frappe.set_user(_role_email("工程文员"))
        approve_material_release(tracker_name, "资料核验无误，正式放行")

        frappe.set_user(_role_email("结构工程师"))
        bom_res = create_bom_draft_for_tracker(tracker_name, bom_items_payload)
        submit_bom_for_review(bom_res["bom_name"], "标准结构BOM提交审核")

        frappe.set_user(_role_email("研发主管"))
        approve_bom(bom_res["bom_name"])

        frappe.set_user(_role_email("计划员"))
        pr_res = generate_pr_for_tracker(tracker_name, required_date=delivery_date)

        if pr_res.get("material_request"):
            frappe.set_user(_role_email("开发采购"))
            wb = get_pr_pricing_workbench(tracker_name)
            wb_items = wb.get("items") or []

            if scenario.target_state == "completed_po":
                pricing_entries = [
                    {
                        "material_request_item": row["material_request_item"],
                        "item_code": row["item_code"],
                        "supplier": price_map[row["item_code"]][0],
                        "unit_price": price_map[row["item_code"]][1],
                        "currency": currency,
                    }
                    for row in wb_items
                ]
                record_pr_item_pricing(tracker_name, pricing_entries)

                frappe.set_user(_role_email("执行采购"))
                po_res = convert_pr_to_purchase_orders(tracker_name)
                po_names = [po["name"] for po in po_res["purchase_orders"]]
                submit_purchase_orders(po_names)
            elif wb_items:
                # Partial pricing: price only first item so remaining shortage triggers pricing gate
                first_row = wb_items[0]
                sup, rate = price_map.get(
                    first_row["item_code"], (DEMO_SUPPLIERS[0], 25.0)
                )
                record_pr_item_pricing(
                    tracker_name,
                    [
                        {
                            "material_request_item": first_row["material_request_item"],
                            "item_code": first_row["item_code"],
                            "supplier": sup,
                            "unit_price": rate,
                            "currency": currency,
                        }
                    ],
                )

    frappe.set_user("Administrator")
    if scenario.backdate_minutes > 0 and tracker_name:
        entered_at = reference_now - timedelta(minutes=scenario.backdate_minutes)
        next_remind_at = entered_at + timedelta(minutes=30)
        frappe.db.set_value("SO Line Tracker", tracker_name, "stage_entered_at", entered_at)
        tracker_doc = frappe.get_doc("SO Line Tracker", tracker_name, for_update=True)
        sync_timers_for_tracker(tracker_doc, now=entered_at)
        active_timers = frappe.get_all(
            "SO Reminder Timer",
            filters={"so_line_tracker": tracker_name, "is_active": 1},
            pluck="name",
        )
        for timer_name in active_timers:
            frappe.db.set_value(
                "SO Reminder Timer",
                timer_name,
                {
                    "entered_at": entered_at,
                    "next_remind_at": next_remind_at,
                },
            )

    current_stage = str(
        frappe.db.get_value("SO Line Tracker", tracker_name, "current_stage") or ""
    )
    return {
        "seed_key": scenario.seed_key,
        "sales_order": so.name,
        "tracker": tracker_name,
        "current_stage": current_stage,
        "status": "created",
    }


def seed_demo_data(password: str | None = None) -> dict[str, Any]:
    """Idempotently seed 9 RBAC accounts, hardware master data, and 5 demo SO scenarios."""
    frappe.set_user("Administrator")
    ensure_base_setup(commit=False)

    company, currency, warehouse = _ensure_company_and_warehouse()
    _ensure_fiscal_years(company)
    selling_pl, buying_pl = _ensure_uoms_and_price_lists(currency)
    _ensure_master_data(company, currency, warehouse, buying_pl)

    effective_password = resolve_demo_password(password)
    users_summary = _ensure_demo_users(effective_password)

    reference_now: datetime = get_datetime(now_datetime())
    scenario_results: list[dict[str, Any]] = []
    newly_created_urgent = False
    for scenario in DEMO_SO_SCENARIOS:
        res = _progress_scenario(
            scenario,
            company=company,
            warehouse=warehouse,
            selling_pl=selling_pl,
            currency=currency,
            reference_now=reference_now,
        )
        if scenario.target_state == "urgent_tomorrow_escalated" and res["status"] == "created":
            newly_created_urgent = True
        scenario_results.append(res)

    reminder_scan: dict[str, Any] | None = None
    if newly_created_urgent:
        frappe.set_user("Administrator")
        reminder_scan = scan_and_dispatch_due_reminders(now=reference_now)

    frappe.set_user("Administrator")
    frappe.db.commit()

    result = {
        "company": company,
        "currency": currency,
        "warehouse": warehouse,
        "users": users_summary,
        "scenarios": scenario_results,
        "reminder_scan": reminder_scan,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return result
