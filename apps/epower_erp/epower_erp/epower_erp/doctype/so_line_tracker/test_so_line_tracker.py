from __future__ import annotations

from typing import Any

import frappe
from epower_erp.api.tracker import get_so_line_tracker_detail, list_so_line_trackers
from epower_erp.epower_erp.report.so_line_tracking_overview.so_line_tracking_overview import (
    execute as execute_tracking_report,
)
from epower_erp.rules.rbac import BUSINESS_ROLES
from epower_erp.rules.so_tracking import (
    CONFIRM_PENDING,
    STAGE_CANCELLED,
    STAGE_PARALLEL_RD,
)
from epower_erp.setup.install import ensure_base_setup
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

test_ignore = [
    "Sales Order",
    "Customer",
    "Item",
    "UOM",
    "User",
    "BOM",
    "Material Request",
    "SO Line Tracker",
]

TEST_USERS: dict[str, str] = {
    "销售跟单": "test-sales@epower.local",
    "研发工程": "test-rd-spec@epower.local",
    "研发项目": "test-rd-sample@epower.local",
    "工程文员": "test-doc-clerk@epower.local",
    "结构工程师": "test-struct-eng@epower.local",
    "研发主管": "test-rd-lead@epower.local",
    "计划员": "test-planner@epower.local",
    "开发采购": "test-sourcing@epower.local",
    "执行采购": "test-buyer@epower.local",
    "System Manager": "test-sysmgr@epower.local",
}


class TestSOLineTrackerIntegration(FrappeTestCase):
    """Integration tests for SO Line Tracker creation, RBAC isolation, and tracking views."""

    company: str
    warehouse: str
    customer: str
    supplier: str
    selling_price_list: str
    buying_price_list: str
    fg_item_1: str
    fg_item_2: str

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        frappe.set_user("Administrator")
        ensure_base_setup(commit=False)
        cls._ensure_master_data()
        cls._ensure_test_users()

    @classmethod
    def _ensure_master_data(cls) -> None:
        if not frappe.db.exists("Warehouse Type", "Transit"):
            frappe.get_doc({"doctype": "Warehouse Type", "name": "Transit"}).insert(
                ignore_permissions=True
            )

        existing_company = frappe.db.get_value("Company", {}, "name")
        if existing_company:
            cls.company = str(existing_company)
        else:
            company_doc = frappe.get_doc(
                {
                    "doctype": "Company",
                    "company_name": "Epower Test Manufacturing",
                    "abbr": "ETM",
                    "default_currency": "CNY",
                    "country": "China",
                }
            )
            company_doc.insert(ignore_permissions=True)
            cls.company = str(company_doc.name)

        existing_wh = frappe.db.get_value(
            "Warehouse", {"company": cls.company, "is_group": 0}, "name"
        )
        if existing_wh:
            cls.warehouse = str(existing_wh)
        else:
            wh_doc = frappe.get_doc(
                {
                    "doctype": "Warehouse",
                    "warehouse_name": "Epower Test Stores",
                    "company": cls.company,
                }
            )
            wh_doc.insert(ignore_permissions=True)
            cls.warehouse = str(wh_doc.name)

        cls.customer = cls._ensure_customer("华东测试客户")
        cls.supplier = cls._ensure_supplier("华南测试供应商")
        cls._ensure_fiscal_year(cls.company)
        cls.selling_price_list = cls._ensure_price_list("Standard Selling", selling=1)
        cls.buying_price_list = cls._ensure_price_list("Standard Buying", buying=1)
        cls.fg_item_1 = cls._ensure_item("TEST-FG-LOCK-01", "精密门锁外壳")
        cls.fg_item_2 = cls._ensure_item("TEST-FG-HINGE-02", "不锈钢合页")

    @classmethod
    def _ensure_tree_leaf(
        cls,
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

    @classmethod
    def _ensure_customer(cls, name: str) -> str:
        if frappe.db.exists("Customer", name):
            return name
        customer_group = cls._ensure_tree_leaf(
            "Customer Group",
            "customer_group_name",
            "parent_customer_group",
            "All Customer Groups",
            "Test Commercial",
        )
        territory = cls._ensure_tree_leaf(
            "Territory",
            "territory_name",
            "parent_territory",
            "All Territories",
            "Test Territory",
        )
        doc = frappe.get_doc(
            {
                "doctype": "Customer",
                "customer_name": name,
                "customer_type": "Company",
                "customer_group": customer_group,
                "territory": territory,
            }
        )
        doc.insert(ignore_permissions=True)
        return str(doc.name)

    @classmethod
    def _ensure_supplier(cls, name: str) -> str:
        if frappe.db.exists("Supplier", name):
            return name
        supplier_group = cls._ensure_tree_leaf(
            "Supplier Group",
            "supplier_group_name",
            "parent_supplier_group",
            "All Supplier Groups",
            "Test Raw Material Suppliers",
        )
        doc = frappe.get_doc(
            {
                "doctype": "Supplier",
                "supplier_name": name,
                "supplier_group": supplier_group,
                "supplier_type": "Company",
            }
        )
        doc.insert(ignore_permissions=True)
        return str(doc.name)

    @classmethod
    def _ensure_fiscal_year(cls, company: str) -> None:
        year_str = str(nowdate())[:4]
        year_start = f"{year_str}-01-01"
        year_end = f"{year_str}-12-31"
        existing = frappe.db.get_value(
            "Fiscal Year",
            {"year_start_date": ["<=", nowdate()], "year_end_date": [">=", nowdate()]},
            "name",
        )
        if existing:
            return
        fy = frappe.get_doc(
            {
                "doctype": "Fiscal Year",
                "year": year_str,
                "year_start_date": year_start,
                "year_end_date": year_end,
                "companies": [{"company": company}],
            }
        )
        fy.insert(ignore_permissions=True)

    @classmethod
    def _ensure_price_list(cls, name: str, *, selling: int = 0, buying: int = 0) -> str:
        if frappe.db.exists("Price List", name):
            return name
        doc = frappe.get_doc(
            {
                "doctype": "Price List",
                "price_list_name": name,
                "currency": "CNY",
                "selling": selling,
                "buying": buying,
                "enabled": 1,
            }
        )
        doc.insert(ignore_permissions=True)
        return str(doc.name)

    @classmethod
    def _ensure_item(cls, item_code: str, item_name: str) -> str:
        if frappe.db.exists("Item", item_code):
            return item_code
        item_group = cls._ensure_tree_leaf(
            "Item Group",
            "item_group_name",
            "parent_item_group",
            "All Item Groups",
            "Test Finished Goods",
        )
        if not frappe.db.exists("UOM", "Nos"):
            frappe.get_doc({"doctype": "UOM", "uom_name": "Nos"}).insert(ignore_permissions=True)
        doc = frappe.get_doc(
            {
                "doctype": "Item",
                "item_code": item_code,
                "item_name": item_name,
                "item_group": item_group,
                "stock_uom": "Nos",
                "is_stock_item": 1,
            }
        )
        doc.insert(ignore_permissions=True)
        return str(doc.name)

    @classmethod
    def _ensure_test_users(cls) -> None:
        for idx, role in enumerate((*BUSINESS_ROLES, "System Manager"), start=1):
            email = TEST_USERS[role]
            if not frappe.db.exists("User", email):
                user_doc = frappe.get_doc(
                    {
                        "doctype": "User",
                        "email": email,
                        "first_name": role,
                        "enabled": 1,
                        "user_type": "System User",
                        "new_password": f"EpowerTest!{idx:02d}Aa",
                        "roles": [{"role": role}],
                    }
                )
                user_doc.insert(ignore_permissions=True)
            else:
                user_doc = frappe.get_doc("User", email)
                existing_roles = {r.role for r in user_doc.roles}
                if role not in existing_roles:
                    user_doc.append("roles", {"role": role})
                    user_doc.save(ignore_permissions=True)

    def tearDown(self) -> None:
        frappe.set_user("Administrator")
        super().tearDown()

    def _create_and_submit_two_line_so(self) -> Any:
        delivery_date = add_days(nowdate(), 14)
        so = frappe.get_doc(
            {
                "doctype": "Sales Order",
                "customer": self.customer,
                "company": self.company,
                "transaction_date": nowdate(),
                "delivery_date": delivery_date,
                "selling_price_list": self.selling_price_list,
                "items": [
                    {
                        "item_code": self.fg_item_1,
                        "qty": 50,
                        "rate": 120,
                        "delivery_date": delivery_date,
                        "warehouse": self.warehouse,
                    },
                    {
                        "item_code": self.fg_item_2,
                        "qty": 80,
                        "rate": 60,
                        "delivery_date": add_days(nowdate(), 20),
                        "warehouse": self.warehouse,
                    },
                ],
            }
        )
        so.insert()
        so.submit()
        return so

    def test_sales_order_submit_creates_trackers_per_line(self) -> None:
        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()

        tracker_names = frappe.get_all(
            "SO Line Tracker",
            filters={"sales_order": so.name},
            pluck="name",
            order_by="so_item_idx asc",
        )
        self.assertEqual(len(tracker_names), 2)

        for idx, so_item in enumerate(so.items):
            tracker = frappe.get_doc("SO Line Tracker", tracker_names[idx])
            self.assertEqual(tracker.sales_order_item, so_item.name)
            self.assertEqual(tracker.item_code, so_item.item_code)
            self.assertEqual(tracker.current_stage, STAGE_PARALLEL_RD)
            self.assertEqual(tracker.spec_confirm_status, CONFIRM_PENDING)
            self.assertEqual(tracker.sample_confirm_status, CONFIRM_PENDING)
            self.assertTrue(bool(tracker.blocking_reason))
            self.assertEqual(len(tracker.history), 1)
            self.assertEqual(tracker.history[0].to_stage, STAGE_PARALLEL_RD)

        so.cancel()
        for name in tracker_names:
            cancelled = frappe.get_doc("SO Line Tracker", name)
            self.assertEqual(cancelled.current_stage, STAGE_CANCELLED)
            self.assertEqual(cancelled.history[-1].to_stage, STAGE_CANCELLED)

    def test_all_business_roles_can_view_tracker_and_report(self) -> None:
        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()

        for role in BUSINESS_ROLES:
            frappe.set_user(TEST_USERS[role])
            items = list_so_line_trackers(sales_order=so.name)
            self.assertEqual(len(items), 2)
            self.assertEqual(items[0]["current_stage"], STAGE_PARALLEL_RD)
            self.assertEqual(
                items[0]["parallel_confirmations"]["spec"]["status"], CONFIRM_PENDING
            )
            self.assertEqual(
                items[0]["parallel_confirmations"]["sample"]["status"], CONFIRM_PENDING
            )
            self.assertEqual(items[0]["linked_documents"]["sales_order"], so.name)
            self.assertGreaterEqual(len(items[0]["history"]), 1)

            detail = get_so_line_tracker_detail(items[0]["name"])
            self.assertEqual(detail["sales_order"], so.name)

            columns, rows = execute_tracking_report({"sales_order": so.name})
            self.assertTrue(len(columns) > 0)
            self.assertEqual(len(rows), 2)

        frappe.set_user("Guest")
        with self.assertRaises(frappe.PermissionError):
            list_so_line_trackers(sales_order=so.name)

    def test_non_purchasing_roles_blocked_from_purchase_prices_and_po_amounts(self) -> None:
        frappe.set_user("Administrator")
        item_price = frappe.get_doc(
            {
                "doctype": "Item Price",
                "item_code": self.fg_item_1,
                "price_list": self.buying_price_list,
                "buying": 1,
                "price_list_rate": 88.5,
                "currency": "CNY",
            }
        )
        item_price.insert(ignore_permissions=True)

        po = frappe.get_doc(
            {
                "doctype": "Purchase Order",
                "supplier": self.supplier,
                "company": self.company,
                "transaction_date": nowdate(),
                "schedule_date": add_days(nowdate(), 7),
                "buying_price_list": self.buying_price_list,
                "items": [
                    {
                        "item_code": self.fg_item_1,
                        "qty": 10,
                        "rate": 88.5,
                        "schedule_date": add_days(nowdate(), 7),
                        "warehouse": self.warehouse,
                    }
                ],
            }
        )
        po.insert(ignore_permissions=True)

        for role in ("销售跟单", "研发工程", "计划员", "研发主管"):
            frappe.set_user(TEST_USERS[role])
            self.assertFalse(frappe.has_permission("Purchase Order", "read", doc=po))
            self.assertFalse(frappe.has_permission("Item Price", "read", doc=item_price))
            with self.assertRaises(frappe.PermissionError):
                frappe.get_list("Purchase Order", filters={"name": po.name})
            with self.assertRaises(frappe.PermissionError):
                frappe.get_list("Item Price", filters={"name": item_price.name})
            with self.assertRaises(frappe.PermissionError):
                frappe.get_doc("Purchase Order", po.name).check_permission("read")
            with self.assertRaises(frappe.PermissionError):
                frappe.get_doc("Item Price", item_price.name).check_permission("read")

        for role in ("开发采购", "执行采购", "System Manager"):
            frappe.set_user(TEST_USERS[role])
            self.assertTrue(frappe.has_permission("Purchase Order", "read", doc=po))
            self.assertTrue(frappe.has_permission("Item Price", "read", doc=item_price))
            po_list = frappe.get_list(
                "Purchase Order",
                filters={"name": po.name},
                fields=["name", "grand_total"],
            )
            self.assertEqual(len(po_list), 1)
            self.assertAlmostEqual(float(po_list[0]["grand_total"]), 885.0)
            ip_list = frappe.get_list(
                "Item Price",
                filters={"name": item_price.name},
                fields=["name", "price_list_rate"],
            )
            self.assertEqual(len(ip_list), 1)
            self.assertAlmostEqual(float(ip_list[0]["price_list_rate"]), 88.5)
