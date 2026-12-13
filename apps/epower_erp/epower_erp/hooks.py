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
}

doc_events = {
    "Sales Order": {
        "on_submit": "epower_erp.controllers.sales_order.on_sales_order_submit",
        "on_cancel": "epower_erp.controllers.sales_order.on_sales_order_cancel",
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
