from __future__ import annotations

import os

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.permissions import add_permission, update_permission_property

from epower_erp.rules.rbac import (
    BUSINESS_ROLES,
    ITEM_PRICE_SENSITIVE_FIELDS,
    MATERIAL_REQUEST_ITEM_SENSITIVE_FIELDS,
    PURCHASE_ORDER_ITEM_SENSITIVE_FIELDS,
    PURCHASE_ORDER_SENSITIVE_FIELDS,
    PURCHASING_ROLES,
)
from epower_erp.rules.setup_defaults import (
    DEFAULT_COUNTRY,
    DEFAULT_CURRENCY,
    DEFAULT_LANG,
    DEFAULT_TIMEZONE,
)

COMMON_READ_DOCTYPES: tuple[str, ...] = (
    "Sales Order",
    "Customer",
    "Item",
    "UOM",
    "Company",
    "Warehouse",
)

SALES_MASTER_READ_DOCTYPES: tuple[str, ...] = (
    "Currency",
    "Price List",
    "Customer Group",
    "Territory",
    "Item Group",
    "Address",
    "Contact",
    "Tax Category",
    "Terms and Conditions",
)

PURCHASING_MASTER_READ_DOCTYPES: tuple[str, ...] = (
    "Supplier",
    "Currency",
    "Price List",
    "Address",
    "Contact",
)

SALES_ORDER_PERMS: dict[str, int] = {
    "read": 1,
    "write": 1,
    "create": 1,
    "submit": 1,
    "cancel": 1,
    "amend": 1,
    "print": 1,
    "report": 1,
}


def _ensure_roles() -> None:
    for role_name in BUSINESS_ROLES:
        if not frappe.db.exists("Role", role_name):
            role = frappe.get_doc(
                {
                    "doctype": "Role",
                    "role_name": role_name,
                    "desk_access": 1,
                }
            )
            role.insert(ignore_permissions=True)


def _grant_docperm(
    doctype: str,
    role: str,
    permlevel: int = 0,
    **flags: int,
) -> None:
    add_permission(doctype, role, permlevel=permlevel)
    for ptype, value in flags.items():
        update_permission_property(doctype, role, permlevel, ptype, value)


def _ensure_role_permissions() -> None:
    # 1. All 9 roles can view SO Line Tracker and read shared reference master data
    for role in BUSINESS_ROLES:
        _grant_docperm("SO Line Tracker", role, permlevel=0, read=1, report=1, print=1)
        for dt in COMMON_READ_DOCTYPES:
            _grant_docperm(dt, role, permlevel=0, read=1)

    # 2. 销售跟单 owns Sales Order creation & submission
    _grant_docperm("Sales Order", "销售跟单", permlevel=0, **SALES_ORDER_PERMS)
    for dt in SALES_MASTER_READ_DOCTYPES:
        _grant_docperm(dt, "销售跟单", permlevel=0, read=1)

    # 3. Only 开发采购 & 执行采购 receive Item Price and Purchase Order permissions (levels 0 & 1)
    for role in PURCHASING_ROLES:
        for dt in PURCHASING_MASTER_READ_DOCTYPES:
            _grant_docperm(dt, role, permlevel=0, read=1)
        _grant_docperm("Item Price", role, permlevel=0, read=1, write=1, create=1)
        _grant_docperm("Item Price", role, permlevel=1, read=1, write=1)

    _grant_docperm("Purchase Order", "开发采购", permlevel=0, read=1, print=1, report=1)
    _grant_docperm("Purchase Order", "开发采购", permlevel=1, read=1)
    _grant_docperm(
        "Purchase Order",
        "执行采购",
        permlevel=0,
        read=1,
        write=1,
        create=1,
        submit=1,
        cancel=1,
        print=1,
        report=1,
    )
    _grant_docperm("Purchase Order", "执行采购", permlevel=1, read=1, write=1)

    # 3b. Ensure System Manager retains full permlevel=0 & 1 access on SO/PO/Item Price
    _grant_docperm("Sales Order", "System Manager", permlevel=0, **SALES_ORDER_PERMS)
    _grant_docperm("Item Price", "System Manager", permlevel=0, read=1, write=1, create=1, delete=1)
    _grant_docperm("Item Price", "System Manager", permlevel=1, read=1, write=1)
    _grant_docperm(
        "Purchase Order",
        "System Manager",
        permlevel=0,
        read=1,
        write=1,
        create=1,
        submit=1,
        cancel=1,
        amend=1,
        report=1,
        print=1,
    )
    _grant_docperm("Purchase Order", "System Manager", permlevel=1, read=1, write=1)

    # 3c. Ticket 02: BOM drafting/review & native File attachment permissions
    _grant_docperm(
        "BOM",
        "结构工程师",
        permlevel=0,
        read=1,
        write=1,
        create=1,
        submit=0,
        cancel=0,
        report=1,
        print=1,
    )
    _grant_docperm("Item Group", "结构工程师", permlevel=0, read=1)
    _grant_docperm("Currency", "结构工程师", permlevel=0, read=1)
    _grant_docperm("File", "结构工程师", permlevel=0, read=1, write=1, create=1)

    _grant_docperm(
        "BOM",
        "研发主管",
        permlevel=0,
        read=1,
        write=1,
        create=0,
        submit=1,
        cancel=1,
        report=1,
        print=1,
    )
    _grant_docperm("File", "研发主管", permlevel=0, read=1)

    for rd_role in ("研发工程", "研发项目", "工程文员"):
        _grant_docperm("File", rd_role, permlevel=0, read=1, create=1)
        _grant_docperm("BOM", rd_role, permlevel=0, read=1)

    _grant_docperm(
        "BOM",
        "System Manager",
        permlevel=0,
        read=1,
        write=1,
        create=1,
        submit=1,
        cancel=1,
        delete=1,
        report=1,
        print=1,
    )
    _grant_docperm("File", "System Manager", permlevel=0, read=1, write=1, create=1, delete=1)

    # 3d. Ticket 03: Net-shortage PR, sourcing pricing, and PO split/submit permissions
    for role in BUSINESS_ROLES:
        _grant_docperm("SO Supply Allocation", role, permlevel=0, read=1, report=1)
    _grant_docperm(
        "SO Supply Allocation",
        "System Manager",
        permlevel=0,
        read=1,
        write=1,
        create=1,
        delete=1,
        report=1,
    )
    _grant_docperm("BOM", "计划员", permlevel=0, read=1, report=1)
    _grant_docperm("Bin", "计划员", permlevel=0, read=1, report=1)
    _grant_docperm("Stock Entry", "计划员", permlevel=0, read=1, report=1)
    _grant_docperm(
        "Material Request",
        "计划员",
        permlevel=0,
        read=1,
        write=1,
        create=1,
        submit=1,
        cancel=1,
        report=1,
        print=1,
    )

    _grant_docperm("BOM", "开发采购", permlevel=0, read=1)
    _grant_docperm("Item Group", "开发采购", permlevel=0, read=1)
    _grant_docperm(
        "Material Request",
        "开发采购",
        permlevel=0,
        read=1,
        write=1,
        report=1,
        print=1,
    )
    _grant_docperm("Material Request", "开发采购", permlevel=1, read=1, write=1)

    _grant_docperm("BOM", "执行采购", permlevel=0, read=1)
    _grant_docperm("Item Group", "执行采购", permlevel=0, read=1)
    _grant_docperm("Cost Center", "执行采购", permlevel=0, read=1)
    _grant_docperm("Account", "执行采购", permlevel=0, read=1)
    _grant_docperm("Tax Category", "执行采购", permlevel=0, read=1)
    _grant_docperm("Terms and Conditions", "执行采购", permlevel=0, read=1)
    _grant_docperm(
        "Material Request",
        "执行采购",
        permlevel=0,
        read=1,
        write=1,
        report=1,
        print=1,
    )
    _grant_docperm("Material Request", "执行采购", permlevel=1, read=1, write=1)

    _grant_docperm(
        "Material Request",
        "System Manager",
        permlevel=0,
        read=1,
        write=1,
        create=1,
        submit=1,
        cancel=1,
        delete=1,
        report=1,
        print=1,
    )
    _grant_docperm("Material Request", "System Manager", permlevel=1, read=1, write=1)
    _grant_docperm(
        "Stock Entry",
        "System Manager",
        permlevel=0,
        read=1,
        write=1,
        create=1,
        submit=1,
        cancel=1,
        delete=1,
        report=1,
    )
    _grant_docperm("Bin", "System Manager", permlevel=0, read=1, report=1)
    _grant_docperm(
        "Supplier",
        "System Manager",
        permlevel=0,
        read=1,
        write=1,
        create=1,
        delete=1,
        report=1,
    )

    # 3e. Ticket 04: Reminder timers, logs & settings RBAC
    for role in BUSINESS_ROLES:
        _grant_docperm("SO Reminder Timer", role, permlevel=0, read=1, report=1)
        _grant_docperm("SO Reminder Log", role, permlevel=0, read=1, report=1)
    for dt in ("SO Reminder Settings", "SO Reminder Timer", "SO Reminder Log"):
        _grant_docperm(
            dt,
            "System Manager",
            permlevel=0,
            read=1,
            write=1,
            create=1,
            delete=1,
            report=1,
        )

    # 4. Defense-in-depth: strip any Custom DocPerm on PO / Item Price (and MR permlevel 1)
    non_purchasing_roles = [r for r in BUSINESS_ROLES if r not in PURCHASING_ROLES]
    if non_purchasing_roles:
        frappe.db.delete(
            "Custom DocPerm",
            {
                "parent": ["in", ["Purchase Order", "Item Price"]],
                "role": ["in", non_purchasing_roles],
            },
        )
        frappe.db.delete(
            "Custom DocPerm",
            {
                "parent": "Material Request",
                "permlevel": 1,
                "role": ["in", non_purchasing_roles],
            },
        )


def _ensure_field_permlevel(doctype: str, fieldname: str, permlevel: int = 1) -> None:
    meta = frappe.get_meta(doctype)
    if not meta.has_field(fieldname):
        return
    target_value = str(permlevel)
    existing_ps = frappe.db.get_value(
        "Property Setter",
        {"doc_type": doctype, "field_name": fieldname, "property": "permlevel"},
        "name",
    )
    if existing_ps:
        current_val = frappe.db.get_value("Property Setter", existing_ps, "value")
        if str(current_val) != target_value:
            frappe.db.set_value("Property Setter", existing_ps, "value", target_value)
        return
    frappe.make_property_setter(
        {
            "doctype": doctype,
            "fieldname": fieldname,
            "property": "permlevel",
            "value": target_value,
            "property_type": "Int",
        },
        ignore_validate=True,
    )


def _ensure_sensitive_field_permlevels() -> None:
    for fieldname in PURCHASE_ORDER_SENSITIVE_FIELDS:
        _ensure_field_permlevel("Purchase Order", fieldname, permlevel=1)
    for fieldname in PURCHASE_ORDER_ITEM_SENSITIVE_FIELDS:
        _ensure_field_permlevel("Purchase Order Item", fieldname, permlevel=1)
    for fieldname in ITEM_PRICE_SENSITIVE_FIELDS:
        _ensure_field_permlevel("Item Price", fieldname, permlevel=1)
    for fieldname in MATERIAL_REQUEST_ITEM_SENSITIVE_FIELDS:
        _ensure_field_permlevel("Material Request Item", fieldname, permlevel=1)


def _ensure_chinese_locale() -> None:
    target_lang = os.environ.get("ERPNEXT_DEFAULT_LANG", DEFAULT_LANG) or DEFAULT_LANG
    target_country = (
        os.environ.get("ERPNEXT_DEFAULT_COUNTRY", DEFAULT_COUNTRY) or DEFAULT_COUNTRY
    )
    target_currency = (
        os.environ.get("ERPNEXT_DEFAULT_CURRENCY", DEFAULT_CURRENCY) or DEFAULT_CURRENCY
    )

    if frappe.db.exists("Currency", target_currency):
        if not frappe.db.get_value("Currency", target_currency, "enabled"):
            frappe.db.set_value("Currency", target_currency, "enabled", 1)

    if frappe.db.exists("DocType", "System Settings"):
        system_settings = frappe.get_single("System Settings")
        dirty = False
        if system_settings.get("language") != target_lang:
            system_settings.language = target_lang
            dirty = True
        if not system_settings.get("time_zone"):
            system_settings.time_zone = DEFAULT_TIMEZONE
            dirty = True
        if not system_settings.get("country") and frappe.db.exists("Country", target_country):
            system_settings.country = target_country
            dirty = True
        if not system_settings.get("currency") and frappe.db.exists("Currency", target_currency):
            system_settings.currency = target_currency
            dirty = True
        if dirty:
            system_settings.save(ignore_permissions=True)

    if not frappe.db.get_default("country") and frappe.db.exists("Country", target_country):
        frappe.db.set_default("country", target_country)
    if not frappe.db.get_default("currency") and frappe.db.exists("Currency", target_currency):
        frappe.db.set_default("currency", target_currency)

    if frappe.db.exists("User", "Administrator"):
        admin_lang = frappe.db.get_value("User", "Administrator", "language")
        if admin_lang != target_lang:
            frappe.db.set_value("User", "Administrator", "language", target_lang)


def _ensure_bom_custom_fields() -> None:
    if not frappe.db.exists("DocType", "BOM"):
        return
    custom_fields = {
        "BOM": [
            {
                "fieldname": "epower_section",
                "fieldtype": "Section Break",
                "label": "协同追踪与审核信息",
                "insert_after": "item_name",
            },
            {
                "fieldname": "epower_so_line_tracker",
                "fieldtype": "Link",
                "label": "关联销售订单行追踪",
                "options": "SO Line Tracker",
                "insert_after": "epower_section",
            },
            {
                "fieldname": "epower_bom_review_status",
                "fieldtype": "Select",
                "label": "BOM审核状态",
                "options": "草稿\n待审核\n已通过\n已驳回",
                "default": "草稿",
                "read_only": 1,
                "insert_after": "epower_so_line_tracker",
            },
            {
                "fieldname": "epower_revision_no",
                "fieldtype": "Int",
                "label": "修订版次",
                "default": "1",
                "read_only": 1,
                "insert_after": "epower_bom_review_status",
            },
            {
                "fieldname": "epower_previous_bom",
                "fieldtype": "Link",
                "label": "上一被驳回版本",
                "options": "BOM",
                "read_only": 1,
                "insert_after": "epower_revision_no",
            },
            {
                "fieldname": "epower_col_break",
                "fieldtype": "Column Break",
                "insert_after": "epower_previous_bom",
            },
            {
                "fieldname": "epower_revision_note",
                "fieldtype": "Small Text",
                "label": "修订改动说明",
                "insert_after": "epower_col_break",
            },
            {
                "fieldname": "epower_reject_reason",
                "fieldtype": "Small Text",
                "label": "驳回原因",
                "read_only": 1,
                "insert_after": "epower_revision_note",
            },
            {
                "fieldname": "epower_rejected_by",
                "fieldtype": "Link",
                "label": "驳回人",
                "options": "User",
                "read_only": 1,
                "insert_after": "epower_reject_reason",
            },
            {
                "fieldname": "epower_rejected_at",
                "fieldtype": "Datetime",
                "label": "驳回时间",
                "read_only": 1,
                "insert_after": "epower_rejected_by",
            },
            {
                "fieldname": "epower_approved_by",
                "fieldtype": "Link",
                "label": "审核通过人",
                "options": "User",
                "read_only": 1,
                "insert_after": "epower_rejected_at",
            },
            {
                "fieldname": "epower_approved_at",
                "fieldtype": "Datetime",
                "label": "审核通过时间",
                "read_only": 1,
                "insert_after": "epower_approved_by",
            },
        ]
    }
    create_custom_fields(custom_fields, ignore_validate=True, update=True)


def _ensure_procurement_custom_fields() -> None:
    custom_fields: dict[str, list[dict[str, object]]] = {}
    if frappe.db.exists("DocType", "Material Request"):
        custom_fields["Material Request"] = [
            {
                "fieldname": "epower_section",
                "fieldtype": "Section Break",
                "label": "协同追踪信息",
                "insert_after": "schedule_date",
            },
            {
                "fieldname": "epower_so_line_tracker",
                "fieldtype": "Link",
                "label": "关联销售订单行追踪",
                "options": "SO Line Tracker",
                "read_only": 1,
                "insert_after": "epower_section",
            },
            {
                "fieldname": "epower_source_bom",
                "fieldtype": "Link",
                "label": "来源物料清单（BOM）",
                "options": "BOM",
                "read_only": 1,
                "insert_after": "epower_so_line_tracker",
            },
        ]
    if frappe.db.exists("DocType", "Material Request Item"):
        custom_fields["Material Request Item"] = [
            {
                "fieldname": "epower_gross_qty",
                "fieldtype": "Float",
                "label": "毛需求数量",
                "read_only": 1,
                "insert_after": "qty",
            },
            {
                "fieldname": "epower_available_qty",
                "fieldtype": "Float",
                "label": "核算可用库存",
                "read_only": 1,
                "insert_after": "epower_gross_qty",
            },
            {
                "fieldname": "epower_on_time_ordered_qty",
                "fieldtype": "Float",
                "label": "核算准时在途",
                "read_only": 1,
                "insert_after": "epower_available_qty",
            },
            {
                "fieldname": "epower_designated_supplier",
                "fieldtype": "Link",
                "label": "指定供应商",
                "options": "Supplier",
                "allow_on_submit": 1,
                "insert_after": "epower_on_time_ordered_qty",
            },
            {
                "fieldname": "epower_confirmed_rate",
                "fieldtype": "Currency",
                "label": "核定采购单价",
                "allow_on_submit": 1,
                "permlevel": 1,
                "insert_after": "epower_designated_supplier",
            },
            {
                "fieldname": "epower_item_price",
                "fieldtype": "Link",
                "label": "关联采购价目",
                "options": "Item Price",
                "read_only": 1,
                "allow_on_submit": 1,
                "permlevel": 1,
                "insert_after": "epower_confirmed_rate",
            },
            {
                "fieldname": "epower_price_confirmed_by",
                "fieldtype": "Link",
                "label": "核价人",
                "options": "User",
                "read_only": 1,
                "allow_on_submit": 1,
                "insert_after": "epower_item_price",
            },
            {
                "fieldname": "epower_price_confirmed_at",
                "fieldtype": "Datetime",
                "label": "核价时间",
                "read_only": 1,
                "allow_on_submit": 1,
                "insert_after": "epower_price_confirmed_by",
            },
        ]
    if frappe.db.exists("DocType", "Purchase Order"):
        custom_fields["Purchase Order"] = [
            {
                "fieldname": "epower_section",
                "fieldtype": "Section Break",
                "label": "协同追踪信息",
                "insert_after": "schedule_date",
            },
            {
                "fieldname": "epower_so_line_tracker",
                "fieldtype": "Link",
                "label": "关联销售订单行追踪",
                "options": "SO Line Tracker",
                "read_only": 1,
                "insert_after": "epower_section",
            },
            {
                "fieldname": "epower_source_material_request",
                "fieldtype": "Link",
                "label": "来源采购请购单（PR）",
                "options": "Material Request",
                "read_only": 1,
                "insert_after": "epower_so_line_tracker",
            },
        ]
    if frappe.db.exists("DocType", "Purchase Order Item"):
        custom_fields["Purchase Order Item"] = [
            {
                "fieldname": "epower_so_line_tracker",
                "fieldtype": "Link",
                "label": "关联销售订单行追踪",
                "options": "SO Line Tracker",
                "read_only": 1,
                "insert_after": "material_request_item",
            },
        ]
    if custom_fields:
        create_custom_fields(custom_fields, ignore_validate=True, update=True)


def _ensure_reminder_defaults() -> None:
    if not frappe.db.exists("DocType", "SO Reminder Settings"):
        return
    settings = frappe.get_single("SO Reminder Settings")
    dirty = False
    if settings.get("outbound_enabled") is None:
        settings.outbound_enabled = 0
        dirty = True
    if not settings.get("remind_interval_minutes"):
        settings.remind_interval_minutes = 30
        dirty = True
    if not settings.get("escalation_threshold_minutes"):
        settings.escalation_threshold_minutes = 240
        dirty = True
    if settings.get("work_hours_enabled") is None:
        settings.work_hours_enabled = 1
        dirty = True
    if not settings.get("work_start_time"):
        settings.work_start_time = "09:00"
        dirty = True
    if not settings.get("work_end_time"):
        settings.work_end_time = "18:30"
        dirty = True
    if settings.get("max_retries") is None:
        settings.max_retries = 2
        dirty = True
    if settings.get("smtp_enabled") is None:
        settings.smtp_enabled = 1
        dirty = True
    if settings.get("wecom_enabled") is None:
        settings.wecom_enabled = 1
        dirty = True

    existing_roles = {row.role for row in (settings.get("role_routes") or [])}
    for role_name in BUSINESS_ROLES:
        if role_name not in existing_roles and frappe.db.exists("Role", role_name):
            settings.append(
                "role_routes",
                {
                    "role": role_name,
                    "enabled": 1,
                    "smtp_emails": "",
                    "wecom_webhook": "",
                },
            )
            dirty = True

    if dirty:
        settings.save(ignore_permissions=True)


def ensure_base_setup(commit: bool = False) -> None:
    """Idempotently configure the 9 business roles, RBAC isolation, and Chinese locale."""
    from epower_erp.patches.v1_0.backfill_tracker_stock_uom import (
        execute as backfill_tracker_stock_uom,
    )

    _ensure_roles()
    _ensure_bom_custom_fields()
    _ensure_procurement_custom_fields()
    _ensure_role_permissions()
    _ensure_sensitive_field_permlevels()
    _ensure_reminder_defaults()
    _ensure_chinese_locale()
    backfill_tracker_stock_uom()
    frappe.clear_cache()
    if commit:
        frappe.db.commit()


def after_install() -> None:
    """Run base RBAC and Chinese locale setup right after app installation."""
    ensure_base_setup(commit=False)


def after_migrate() -> None:
    """Reconcile permissions and pending timers after schema changes."""
    from epower_erp.controllers.reminders import backfill_active_timers

    ensure_base_setup(commit=False)
    backfill_active_timers()
