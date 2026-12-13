from __future__ import annotations

app_name = "epower_erp"
app_title = "Epower ERP"
app_publisher = "Epower ERP Team"
app_description = "Discrete manufacturing SO-to-procurement collaboration app on ERPNext"
app_email = "erp@epower.local"
app_license = "mit"

required_apps = ["erpnext"]

after_install = "epower_erp.setup.install.after_install"
after_migrate = "epower_erp.setup.install.after_migrate"

doctype_js = {
    "Sales Order": "public/js/sales_order.js",
    "BOM": ["public/js/bom_diff.js", "public/js/bom.js"],
    "SO Line Tracker": ["public/js/bom_diff.js", "public/js/procurement_actions.js"],
    "Material Request": ["public/js/procurement_actions.js", "public/js/material_request.js"],
    "Purchase Order": "public/js/purchase_order.js",
}

doc_events = {
    "Sales Order": {
        "on_submit": "epower_erp.controllers.sales_order.on_sales_order_submit",
        "on_cancel": "epower_erp.controllers.sales_order.on_sales_order_cancel",
    },
    "BOM": {
        "validate": "epower_erp.controllers.bom.on_bom_validate",
        "on_update": "epower_erp.controllers.bom.on_bom_update",
        "before_submit": "epower_erp.controllers.bom.on_bom_before_submit",
        "on_submit": "epower_erp.controllers.bom.on_bom_submit",
    },
    "Material Request": {
        "validate": "epower_erp.controllers.procurement.on_material_request_validate",
        "before_submit": "epower_erp.controllers.procurement.on_material_request_before_submit",
        "on_cancel": "epower_erp.controllers.procurement.on_material_request_cancel",
    },
    "Purchase Order": {
        "validate": "epower_erp.controllers.procurement.on_purchase_order_validate",
        "before_submit": "epower_erp.controllers.procurement.on_purchase_order_before_submit",
        "on_submit": "epower_erp.controllers.procurement.on_purchase_order_submit",
        "on_cancel": "epower_erp.controllers.procurement.on_purchase_order_cancel",
        "on_trash": "epower_erp.controllers.procurement.on_purchase_order_trash",
    },
    "SO Line Tracker": {
        "after_insert": "epower_erp.controllers.reminders.on_tracker_after_insert",
        "on_update": "epower_erp.controllers.reminders.on_tracker_on_update",
    },
}

scheduler_events = {
    "cron": {
        "* * * * *": [
            "epower_erp.controllers.reminders.run_scheduled_reminder_scan",
        ],
    },
}

permission_query_conditions = {
    "Purchase Order": (
        "epower_erp.permissions.purchasing.get_purchase_order_permission_query_conditions"
    ),
    "Item Price": (
        "epower_erp.permissions.purchasing.get_item_price_permission_query_conditions"
    ),
}

has_permission = {
    "Purchase Order": "epower_erp.permissions.purchasing.has_purchase_order_permission",
    "Item Price": "epower_erp.permissions.purchasing.has_item_price_permission",
}

override_whitelisted_methods = {
    "frappe.desk.page.setup_wizard.setup_wizard.setup_complete": (
        "epower_erp.setup.setup_wizard.setup_complete_with_defaults"
    ),
}
