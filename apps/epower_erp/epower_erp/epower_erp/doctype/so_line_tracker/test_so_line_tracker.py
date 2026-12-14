from __future__ import annotations

import base64
from datetime import datetime, timedelta
from typing import Any

import frappe
from epower_erp.api.bom_review import (
    approve_bom,
    create_bom_draft_for_tracker,
    get_bom_version_diff,
    reject_bom,
    submit_bom_for_review,
)
from epower_erp.api.procurement import (
    convert_pr_to_purchase_orders,
    generate_pr_for_tracker,
    get_pr_pricing_workbench,
    get_procurement_detail,
    preview_net_shortage,
    record_pr_item_pricing,
    submit_purchase_order,
    submit_purchase_orders,
)
from epower_erp.api.rd_workflow import (
    approve_material_release,
    return_material_release,
    submit_sample_confirmation,
    submit_spec_confirmation,
    upload_tracker_attachment,
)
from epower_erp.api.reminders import (
    get_reminder_status_for_tracker,
    list_reminder_logs,
    trigger_reminder_scan_now,
)
from epower_erp.api.tracker import get_so_line_tracker_detail, list_so_line_trackers
from epower_erp.controllers.reminders import scan_and_dispatch_due_reminders
from epower_erp.epower_erp.report.so_line_tracking_overview.so_line_tracking_overview import (
    execute as execute_tracking_report,
)
from epower_erp.notifications import InMemoryRecorderChannel
from epower_erp.rules.bom_review import BOM_APPROVED, BOM_DRAFT, BOM_REJECTED
from epower_erp.rules.procurement import PRICING_PENDING, PRICING_READY
from epower_erp.rules.rbac import BUSINESS_ROLES, PURCHASING_ROLES, SENSITIVE_PAYLOAD_KEYS
from epower_erp.rules.rd_workflow import RELEASE_APPROVED, RELEASE_RETURNED
from epower_erp.rules.reminders import (
    CHANNEL_INTERNAL,
    CHANNEL_SMTP,
    CHANNEL_WECOM,
    LOG_TYPE_ESCALATION,
    LOG_TYPE_REMINDER,
    STATUS_ARCHIVED,
    STATUS_SENT,
    STATUS_SILENCED,
)
from epower_erp.rules.so_tracking import (
    CONFIRM_APPROVED,
    CONFIRM_PENDING,
    STAGE_CANCELLED,
    STAGE_MATERIALS_READY,
    STAGE_PARALLEL_RD,
    STAGE_PENDING_BOM,
    STAGE_PENDING_PO,
    STAGE_PENDING_PR,
    STAGE_PENDING_PRICING,
    STAGE_PENDING_RELEASE,
    STAGE_PO_COMPLETED,
)
from epower_erp.setup.install import ensure_base_setup
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate
from frappe.utils.file_manager import save_file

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

SAMPLE_PDF_B64 = (
    "JVBERi0xLjMKJeLjz9MKMSAwIG9iago8PAovUHJvZHVjZXIgKHB5cGRmKQo+PgplbmRvYmoKMiAwIG9iago8PAovVHlw"
    "ZSAvUGFnZXMKL0NvdW50IDEKL0tpZHMgWyA0IDAgUiBdCj4+CmVuZG9iagozIDAgb2JqCjw8Ci9UeXBlIC9DYXRhbG9n"
    "Ci9QYWdlcyAyIDAgUgo+PgplbmRvYmoKNCAwIG9iago8PAovVHlwZSAvUGFnZQovUmVzb3VyY2VzIDw8Cj4+Ci9NZWRp"
    "YUJveCBbIDAuMCAwLjAgNzIgNzIgXQovUGFyZW50IDIgMCBSCj4+CmVuZG9iagp4cmVmCjAgNQowMDAwMDAwMDAwIDY1"
    "NTM1IGYgCjAwMDAwMDAwMTUgMDAwMDAgbiAKMDAwMDAwMDA1NCAwMDAwMCBuIAowMDAwMDAwMTEzIDAwMDAwIG4gCjAw"
    "MDAwMDAxNjIgMDAwMDAgbiAKdHJhaWxlcgo8PAovU2l6ZSA1Ci9Sb290IDMgMCBSCi9JbmZvIDEgMCBSCj4+CnN0YXJ0"
    "eHJlZgoyNTQKJSVFT0YK"
)
SAMPLE_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class TestSOLineTrackerIntegration(FrappeTestCase):
    """Integration tests for SO Line Tracker creation, RBAC isolation, and tracking views."""

    company: str
    warehouse: str
    customer: str
    supplier: str
    supplier_2: str
    selling_price_list: str
    buying_price_list: str
    fg_item_1: str
    fg_item_2: str
    rm_steel: str
    rm_screw: str
    rm_gasket: str
    rm_nut: str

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

        cls.currency = frappe.db.get_value("Company", cls.company, "default_currency")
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
        cls.supplier_2 = cls._ensure_supplier("华东测试供应商B")
        cls._ensure_fiscal_year(cls.company)
        cls.selling_price_list = cls._ensure_price_list("Standard Selling", selling=1)
        cls.buying_price_list = cls._ensure_price_list("Standard Buying", buying=1)
        cls.fg_item_1 = cls._ensure_item(
            "TEST-FG-LOCK-01-" + frappe.generate_hash(length=6), "精密门锁外壳"
        )
        cls.fg_item_2 = cls._ensure_item("TEST-FG-HINGE-02", "不锈钢合页")
        cls.rm_steel = cls._ensure_item("TEST-RM-STEEL", "304不锈钢板")
        cls.rm_screw = cls._ensure_item("TEST-RM-SCREW", "M4螺丝")
        cls.rm_gasket = cls._ensure_item("TEST-RM-GASKET", "旧款垫片")
        cls.rm_nut = cls._ensure_item("TEST-RM-NUT", "防松螺母")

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
            self.assertEqual(items[0]["parallel_confirmations"]["spec"]["status"], CONFIRM_PENDING)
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

        non_purchasing_roles = tuple(
            role for role in BUSINESS_ROLES if role not in PURCHASING_ROLES
        )
        self.assertEqual(len(non_purchasing_roles), 7)
        for role in non_purchasing_roles:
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

    def test_setup_wizard_normalizes_empty_country_and_currency_defaults(self) -> None:
        from epower_erp.setup.setup_wizard import setup_complete_with_defaults

        system_settings = frappe.get_single("System Settings")
        self.assertEqual(system_settings.language, "zh")
        self.assertTrue(bool(system_settings.country))
        self.assertTrue(bool(system_settings.currency))

        result = setup_complete_with_defaults({"country": "", "currency": ""})
        self.assertEqual(result.get("status"), "ok")

    def test_parallel_rd_confirmations_attachments_and_material_release_return(self) -> None:
        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()
        trackers = list_so_line_trackers(sales_order=so.name)
        t1 = trackers[0]["name"]
        t2 = trackers[1]["name"]

        pdf_b64 = SAMPLE_PDF_B64
        png_b64 = SAMPLE_PNG_B64

        # Cross-role guard: 研发项目 cannot submit 符方; 研发工程 cannot submit 样板确认
        frappe.set_user(TEST_USERS["研发项目"])
        with self.assertRaises(frappe.PermissionError):
            submit_spec_confirmation(t1, remark="越权提交")

        # Line 2: only 符方 passes -> 工程文员 cannot release or return yet (only in 待物料放行)
        frappe.set_user(TEST_USERS["研发工程"])
        submit_spec_confirmation(t2, remark="L2符方通过")
        frappe.set_user(TEST_USERS["工程文员"])
        with self.assertRaises(frappe.ValidationError):
            approve_material_release(t2, note="未打样尝试放行")
        with self.assertRaises(frappe.ValidationError):
            return_material_release(t2, reason="并行确认阶段越界退回", target="spec")

        # Line 1: parallel 符方 + PDF & 样板确认 + PNG with mutual visibility
        frappe.set_user(TEST_USERS["研发工程"])
        spec_res = submit_spec_confirmation(
            t1,
            remark="图纸尺寸与公差确认符合要求",
            attachment_filename="spec-drawing.pdf",
            attachment_content_base64=pdf_b64,
        )
        self.assertEqual(spec_res["current_stage"], STAGE_PARALLEL_RD)

        frappe.set_user(TEST_USERS["研发项目"])
        seen_by_sample = get_so_line_tracker_detail(t1)
        self.assertEqual(
            seen_by_sample["parallel_confirmations"]["spec"]["status"], CONFIRM_APPROVED
        )
        self.assertEqual(
            seen_by_sample["parallel_confirmations"]["spec"]["remark"],
            "图纸尺寸与公差确认符合要求",
        )
        sample_res = submit_sample_confirmation(
            t1,
            remark="首件打样外观合格",
            attachment_filename="sample-photo.png",
            attachment_content_base64=png_b64,
        )
        self.assertEqual(sample_res["current_stage"], STAGE_PENDING_RELEASE)

        frappe.set_user(TEST_USERS["研发工程"])
        seen_by_spec = get_so_line_tracker_detail(t1)
        self.assertEqual(
            seen_by_spec["parallel_confirmations"]["sample"]["status"], CONFIRM_APPROVED
        )
        self.assertEqual(len(seen_by_spec["attachments"]), 2)

        # 工程文员 returns Line 1 to 研发项目 with reason, resetting 样板确认
        frappe.set_user(TEST_USERS["工程文员"])
        ret_res = return_material_release(t1, reason="样板照片不清晰，需补拍", target="sample")
        self.assertEqual(ret_res["current_stage"], STAGE_PARALLEL_RD)
        self.assertEqual(ret_res["material_release_status"], RELEASE_RETURNED)
        self.assertEqual(ret_res["sample_confirm_status"], CONFIRM_PENDING)
        self.assertEqual(ret_res["spec_confirm_status"], CONFIRM_APPROVED)

        # 研发项目 re-confirms, then 工程文员 approves release
        frappe.set_user(TEST_USERS["研发项目"])
        submit_sample_confirmation(t1, remark="已补拍高清样板照片")
        frappe.set_user(TEST_USERS["工程文员"])
        rel_res = approve_material_release(t1, note="资料齐备，正式放行")
        self.assertEqual(rel_res["current_stage"], STAGE_PENDING_BOM)
        self.assertEqual(rel_res["material_release_status"], RELEASE_APPROVED)

    def test_bom_drafting_hard_gate_no_self_approval_and_multi_round_rejection(self) -> None:
        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()
        trackers = list_so_line_trackers(sales_order=so.name)
        t1 = trackers[0]["name"]
        t2 = trackers[1]["name"]

        # Ensure a dual-role user (结构工程师 + 研发主管) cannot self-approve own BOM
        dual_email = "test-dual-eng-lead@epower.local"
        if not frappe.db.exists("User", dual_email):
            frappe.get_doc(
                {
                    "doctype": "User",
                    "email": dual_email,
                    "first_name": "双岗测试",
                    "enabled": 1,
                    "user_type": "System User",
                    "new_password": "EpowerTest!99Aa",
                    "roles": [{"role": "结构工程师"}, {"role": "研发主管"}],
                }
            ).insert(ignore_permissions=True)

        # 结构工程师 can draft BOM even BEFORE material release + upload native attachment
        frappe.set_user(TEST_USERS["结构工程师"])
        draft_res = create_bom_draft_for_tracker(
            t1,
            items=[
                {"item_code": self.rm_steel, "qty": 2.0},
                {"item_code": self.rm_screw, "qty": 4.0},
                {"item_code": self.rm_gasket, "qty": 1.0},
            ],
        )
        bom_v1 = draft_res["bom_name"]
        upload_tracker_attachment(t1, "bom-assembly.pdf", SAMPLE_PDF_B64, category="BOM")

        # Hard gate 1: 研发主管 CANNOT approve even a submitted early BOM before release
        submit_bom_for_review(bom_v1, revision_note="初版结构拆解")
        frappe.set_user(TEST_USERS["研发主管"])
        with self.assertRaises(frappe.ValidationError):
            approve_bom(bom_v1)

        # Hard gate 2 (tested on line 2): self-approval forbidden even after release
        frappe.set_user(TEST_USERS["研发工程"])
        submit_spec_confirmation(t2, remark="L2符方通过")
        frappe.set_user(TEST_USERS["研发项目"])
        submit_sample_confirmation(t2, remark="L2样板通过")
        frappe.set_user(TEST_USERS["工程文员"])
        approve_material_release(t2, note="L2物料放行通过")

        frappe.set_user(dual_email)
        dual_bom = create_bom_draft_for_tracker(
            t2,
            items=[{"item_code": self.rm_steel, "qty": 2.0}],
        )["bom_name"]
        submit_bom_for_review(dual_bom, revision_note="双岗测试提交")
        with self.assertRaises(frappe.PermissionError):
            approve_bom(dual_bom)

        # Complete parallel confirmations + material release on line 1
        frappe.set_user(TEST_USERS["研发工程"])
        submit_spec_confirmation(t1, remark="符方通过")
        frappe.set_user(TEST_USERS["研发项目"])
        submit_sample_confirmation(t1, remark="样板通过")
        frappe.set_user(TEST_USERS["工程文员"])
        approve_material_release(t1, note="物料放行通过")

        # 研发主管 rejects BOM v1 with reason -> v2 draft created preserving v1 items
        frappe.set_user(TEST_USERS["研发主管"])
        rej_res = reject_bom(bom_v1, reject_reason="缺少防松螺母，钢板单耗需由2调至3")
        bom_v2 = rej_res["next_draft_bom"]
        self.assertEqual(rej_res["next_revision_no"], 2)

        v1_doc = frappe.get_doc("BOM", bom_v1)
        self.assertEqual(v1_doc.epower_bom_review_status, BOM_REJECTED)

        # Obsolete rejected BOM v1 cannot be approved directly
        with self.assertRaises(frappe.ValidationError):
            approve_bom(bom_v1)

        # Historical rejected BOM cannot be edited directly
        frappe.set_user(TEST_USERS["结构工程师"])
        v1_doc.epower_revision_note = "非法修改历史版本"
        with self.assertRaises(frappe.ValidationError):
            v1_doc.save()

        # Resubmit v2 without revision_note must fail
        with self.assertRaises(frappe.ValidationError):
            submit_bom_for_review(bom_v2, revision_note="   ")

        # Edit v2: add RM-NUT, remove RM-GASKET, change RM-STEEL qty 2 -> 3
        v2_doc = frappe.get_doc("BOM", bom_v2)
        v2_doc.items = [row for row in v2_doc.items if row.item_code != self.rm_gasket]
        for row in v2_doc.items:
            if row.item_code == self.rm_steel:
                row.qty = 3.0
        v2_doc.append("items", {"item_code": self.rm_nut, "qty": 4.0})
        v2_doc.save()
        submit_bom_for_review(
            bom_v2,
            revision_note="新增防松螺母4个，删除旧款垫片，钢板单耗调整为3",
        )

        # 研发主管 inspects version diff and approves v2
        frappe.set_user(TEST_USERS["研发主管"])
        diff = get_bom_version_diff(bom_v2)
        self.assertEqual([x["item_code"] for x in diff["added"]], [self.rm_nut])
        self.assertEqual([x["item_code"] for x in diff["removed"]], [self.rm_gasket])
        self.assertEqual(len(diff["changed"]), 1)
        self.assertEqual(diff["changed"][0]["item_code"], self.rm_steel)
        self.assertAlmostEqual(float(diff["changed"][0]["old_qty"]), 2.0)
        self.assertAlmostEqual(float(diff["changed"][0]["new_qty"]), 3.0)

        app_res = approve_bom(bom_v2)
        self.assertEqual(app_res["docstatus"], 1)
        self.assertEqual(app_res["review_status"], BOM_APPROVED)

        # Post-BOM stage cannot be rewound via material release/return
        frappe.set_user(TEST_USERS["工程文员"])
        with self.assertRaises(frappe.ValidationError):
            return_material_release(t1, reason="越界退回", target="both")

        detail = get_so_line_tracker_detail(t1)
        self.assertEqual(detail["current_stage"], STAGE_PENDING_PR)
        self.assertEqual(detail["linked_documents"]["bom"], bom_v2)
        self.assertEqual(len(detail["bom_review_logs"]), 4)
        self.assertEqual(
            [log["action"] for log in detail["bom_review_logs"]],
            ["提交审核", "驳回", "提交审核", "审核通过"],
        )

    def test_bom_v1_v2_v3_consecutive_rejections_unit_diff_and_post_approval_lock(self) -> None:
        frappe.set_user("Administrator")
        if not frappe.db.exists("UOM", "盒"):
            frappe.get_doc({"doctype": "UOM", "uom_name": "盒"}).insert(ignore_permissions=True)
        screw_item = frappe.get_doc("Item", self.rm_screw)
        if not any(row.uom == "盒" for row in (screw_item.uoms or [])):
            screw_item.append("uoms", {"uom": "盒", "conversion_factor": 10.0})
            screw_item.save(ignore_permissions=True)

        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()
        t1 = list_so_line_trackers(sales_order=so.name)[0]["name"]

        cancel_so = self._create_and_submit_two_line_so()
        t_cancel = list_so_line_trackers(sales_order=cancel_so.name)[0]["name"]
        frappe.set_user("Administrator")
        cancel_so.cancel()

        # Cancelled tracker blocks BOM drafting immediately
        frappe.set_user(TEST_USERS["结构工程师"])
        with self.assertRaises(frappe.ValidationError):
            create_bom_draft_for_tracker(
                t_cancel,
                items=[{"item_code": self.rm_steel, "qty": 1.0}],
            )

        # Advance t1 through R&D confirmations + material release
        frappe.set_user(TEST_USERS["研发工程"])
        submit_spec_confirmation(t1, remark="V123符方确认通过")
        frappe.set_user(TEST_USERS["研发项目"])
        submit_sample_confirmation(t1, remark="V123样板确认通过")
        frappe.set_user(TEST_USERS["工程文员"])
        approve_material_release(t1, note="V123物料放行通过")

        # 结构工程师 creates V1 draft with extra item metadata & attached BOM PDF
        frappe.set_user(TEST_USERS["结构工程师"])
        bom_v1 = create_bom_draft_for_tracker(
            t1,
            items=[
                {"item_code": self.rm_steel, "qty": 2.0},
                {"item_code": self.rm_screw, "qty": 4.0},
            ],
        )["bom_name"]
        v1_doc = frappe.get_doc("BOM", bom_v1)
        for row in v1_doc.items:
            if row.item_code == self.rm_steel:
                row.description = "主壳体304不锈钢板材"
                row.source_warehouse = self.warehouse
        v1_doc.save()
        v1_file = save_file(
            "v1-assembly.pdf",
            base64.b64decode(SAMPLE_PDF_B64) + b"\n%v1-bom-spec\n",
            "BOM",
            bom_v1,
            is_private=1,
        )

        # Cannot create duplicate draft alongside active draft V1
        with self.assertRaises(frappe.ValidationError):
            create_bom_draft_for_tracker(
                t1,
                items=[{"item_code": self.rm_steel, "qty": 1.0}],
            )

        # Submit V1 -> cannot edit directly while 待审核
        submit_bom_for_review(bom_v1, revision_note="初版结构BOM提交")
        v1_doc.reload()
        v1_doc.items[0].qty = 99.0
        with self.assertRaises(frappe.ValidationError):
            v1_doc.save()

        # Blank reject reason rejected
        frappe.set_user(TEST_USERS["研发主管"])
        with self.assertRaises(frappe.ValidationError):
            reject_bom(bom_v1, reject_reason="  ")

        # 1st Rejection: V1 -> V2 preserves item fields + attachment
        rej1 = reject_bom(
            bom_v1,
            reject_reason="请按10件批量基数编制，并用盒装核算M4螺丝，钢板单耗调至2.5",
        )
        bom_v2 = rej1["next_draft_bom"]
        self.assertEqual(rej1["next_revision_no"], 2)

        v2_doc = frappe.get_doc("BOM", bom_v2)
        self.assertEqual(v2_doc.epower_bom_review_status, BOM_DRAFT)
        self.assertEqual(v2_doc.epower_previous_bom, bom_v1)
        steel_v2 = next(r for r in v2_doc.items if r.item_code == self.rm_steel)
        self.assertEqual(steel_v2.description, "主壳体304不锈钢板材")
        self.assertEqual(steel_v2.source_warehouse, self.warehouse)
        v2_files = frappe.get_all(
            "File",
            filters={"attached_to_doctype": "BOM", "attached_to_name": bom_v2},
            fields=["file_name"],
        )
        self.assertIn(v1_file.file_name, [f["file_name"] for f in v2_files])

        # Historical V1 cannot be re-submitted, rejected, or approved
        frappe.set_user(TEST_USERS["结构工程师"])
        with self.assertRaises(frappe.ValidationError):
            submit_bom_for_review(bom_v1, revision_note="历史版本重提")
        frappe.set_user(TEST_USERS["研发主管"])
        with self.assertRaises(frappe.ValidationError):
            reject_bom(bom_v1, reject_reason="重复驳回V1")
        with self.assertRaises(frappe.ValidationError):
            approve_bom(bom_v1)

        # Edit V2: output quantity = 10, RM-STEEL = 25 (2.5/unit), RM-SCREW = 4 盒 (4.0 Nos/unit!)
        frappe.set_user(TEST_USERS["结构工程师"])
        v2_doc.quantity = 10.0
        for row in v2_doc.items:
            if row.item_code == self.rm_steel:
                row.qty = 25.0
            elif row.item_code == self.rm_screw:
                row.uom = "盒"
                row.conversion_factor = 10.0
                row.qty = 4.0
        v2_doc.save()
        submit_bom_for_review(
            bom_v2,
            revision_note="改为10件批量：钢板25Kg(2.5/件)，M4螺丝4盒(4/件不变)",
        )

        # Verify V1->V2 per-unit diff: screw unchanged (4.0 == 40/10), steel +0.5/unit
        frappe.set_user(TEST_USERS["研发主管"])
        diff_v2 = get_bom_version_diff(bom_v2)
        self.assertAlmostEqual(float(diff_v2["current_bom_qty"]), 10.0)
        self.assertEqual(diff_v2["unchanged_count"], 1)
        self.assertEqual(len(diff_v2["changed"]), 1)
        self.assertEqual(diff_v2["changed"][0]["item_code"], self.rm_steel)
        self.assertAlmostEqual(float(diff_v2["changed"][0]["old_qty"]), 2.0)
        self.assertAlmostEqual(float(diff_v2["changed"][0]["new_qty"]), 2.5)
        self.assertAlmostEqual(float(diff_v2["changed"][0]["delta"]), 0.5)

        # 2nd Rejection: V2 -> V3 preserves qty=10, UOM conversion, fields, attachment
        rej2 = reject_bom(bom_v2, reject_reason="需将M4螺丝单耗提高至每件5颗并增加防松螺母")
        bom_v3 = rej2["next_draft_bom"]
        self.assertEqual(rej2["next_revision_no"], 3)

        v3_doc = frappe.get_doc("BOM", bom_v3)
        self.assertEqual(v3_doc.epower_bom_review_status, BOM_DRAFT)
        self.assertEqual(v3_doc.epower_previous_bom, bom_v2)
        self.assertAlmostEqual(float(v3_doc.quantity), 10.0)
        screw_v3 = next(r for r in v3_doc.items if r.item_code == self.rm_screw)
        self.assertEqual(screw_v3.uom, "盒")
        self.assertAlmostEqual(float(screw_v3.conversion_factor), 10.0)
        steel_v3 = next(r for r in v3_doc.items if r.item_code == self.rm_steel)
        self.assertEqual(steel_v3.description, "主壳体304不锈钢板材")
        self.assertEqual(steel_v3.source_warehouse, self.warehouse)
        v3_files = frappe.get_all(
            "File",
            filters={"attached_to_doctype": "BOM", "attached_to_name": bom_v3},
            fields=["file_name"],
        )
        self.assertIn(v1_file.file_name, [f["file_name"] for f in v3_files])

        # Historical V2 is now also locked
        with self.assertRaises(frappe.ValidationError):
            approve_bom(bom_v2)

        # Edit V3: RM-SCREW 4 盒 -> 5 盒 (5.0/unit), add RM-NUT = 10 Nos (1.0/unit)
        frappe.set_user(TEST_USERS["结构工程师"])
        for row in v3_doc.items:
            if row.item_code == self.rm_screw:
                row.qty = 5.0
        v3_doc.append("items", {"item_code": self.rm_nut, "qty": 10.0})
        v3_doc.save()
        submit_bom_for_review(bom_v3, revision_note="M4螺丝调至5盒/10件，新增防松螺母10个/10件")

        frappe.set_user(TEST_USERS["研发主管"])
        diff_v3 = get_bom_version_diff(bom_v3)
        self.assertEqual(diff_v3["unchanged_count"], 1)
        self.assertEqual([x["item_code"] for x in diff_v3["added"]], [self.rm_nut])
        self.assertAlmostEqual(float(diff_v3["added"][0]["qty"]), 1.0)
        self.assertEqual(len(diff_v3["changed"]), 1)
        self.assertEqual(diff_v3["changed"][0]["item_code"], self.rm_screw)
        self.assertAlmostEqual(float(diff_v3["changed"][0]["old_qty"]), 4.0)
        self.assertAlmostEqual(float(diff_v3["changed"][0]["new_qty"]), 5.0)
        self.assertAlmostEqual(float(diff_v3["changed"][0]["delta"]), 1.0)

        # Approve V3 -> transitions to 待采购请购
        app3 = approve_bom(bom_v3)
        self.assertEqual(app3["docstatus"], 1)
        self.assertEqual(app3["review_status"], BOM_APPROVED)

        detail = get_so_line_tracker_detail(t1)
        self.assertEqual(detail["current_stage"], STAGE_PENDING_PR)
        self.assertEqual(detail["linked_documents"]["bom"], bom_v3)
        self.assertEqual(detail["active_bom_info"]["name"], bom_v3)
        self.assertEqual(len(detail["bom_review_logs"]), 6)
        self.assertEqual(
            [log["action"] for log in detail["bom_review_logs"]],
            ["提交审核", "驳回", "提交审核", "驳回", "提交审核", "审核通过"],
        )

        # P1-1 & P1-2: Approved active_bom cannot be overwritten, re-submitted, or rewound
        frappe.set_user(TEST_USERS["结构工程师"])
        with self.assertRaises(frappe.ValidationError):
            create_bom_draft_for_tracker(
                t1,
                items=[{"item_code": self.rm_steel, "qty": 1.0}],
            )
        rogue_bom = frappe.get_doc(
            {
                "doctype": "BOM",
                "item": self.fg_item_1,
                "company": self.company,
                "currency": "CNY",
                "quantity": 1,
                "rm_cost_as_per": "Valuation Rate",
                "epower_so_line_tracker": t1,
                "items": [{"item_code": self.rm_steel, "qty": 1.0}],
            }
        )
        with self.assertRaises(frappe.ValidationError):
            rogue_bom.insert()

        frappe.set_user(TEST_USERS["研发主管"])
        with self.assertRaises(frappe.ValidationError):
            reject_bom(bom_v3, reject_reason="尝试越界驳回已通过BOM")

        tracker_after = frappe.get_doc("SO Line Tracker", t1)
        self.assertEqual(tracker_after.current_stage, STAGE_PENDING_PR)
        self.assertEqual(tracker_after.active_bom, bom_v3)
        self.assertEqual(tracker_after.bom_review_status, BOM_APPROVED)

    def _advance_tracker_to_approved_bom(
        self, tracker_name: str, bom_items: list[dict[str, Any]]
    ) -> str:
        frappe.set_user(TEST_USERS["研发工程"])
        submit_spec_confirmation(tracker_name, remark="符方通过")
        frappe.set_user(TEST_USERS["研发项目"])
        submit_sample_confirmation(tracker_name, remark="样板通过")
        frappe.set_user(TEST_USERS["工程文员"])
        approve_material_release(tracker_name, note="物料放行通过")

        frappe.set_user(TEST_USERS["结构工程师"])
        bom_name = str(create_bom_draft_for_tracker(tracker_name, items=bom_items)["bom_name"])
        submit_bom_for_review(bom_name, revision_note="初版BOM提交")
        frappe.set_user(TEST_USERS["研发主管"])
        approve_bom(bom_name)
        return bom_name

    def _create_isolated_warehouse(self, name: str) -> str:
        wh_name = frappe.db.get_value(
            "Warehouse", {"warehouse_name": name, "company": self.company}, "name"
        )
        if wh_name:
            return str(wh_name)
        doc = frappe.get_doc(
            {
                "doctype": "Warehouse",
                "warehouse_name": name,
                "company": self.company,
            }
        )
        doc.insert(ignore_permissions=True)
        return str(doc.name)

    def _assert_no_sensitive_keys(self, obj: Any, path: str = "") -> None:
        if isinstance(obj, dict):
            for key, val in obj.items():
                key_path = f"{path}.{key}" if path else str(key)
                self.assertNotIn(
                    key,
                    SENSITIVE_PAYLOAD_KEYS,
                    f"Sensitive key leaked at {key_path}",
                )
                self._assert_no_sensitive_keys(val, key_path)
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                self._assert_no_sensitive_keys(item, f"{path}[{idx}]")

    def test_pr_generation_requires_approved_bom_and_defaults_required_date(self) -> None:
        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()
        trackers = list_so_line_trackers(sales_order=so.name)
        t1 = trackers[0]["name"]
        t2 = trackers[1]["name"]
        so_delivery_1 = str(trackers[0]["delivery_date"])

        # Draft/unapproved BOM blocks PR generation (both API and raw Material Request insert)
        frappe.set_user(TEST_USERS["结构工程师"])
        bom_1 = str(
            create_bom_draft_for_tracker(t1, items=[{"item_code": self.rm_steel, "qty": 1.0}])[
                "bom_name"
            ]
        )

        frappe.set_user(TEST_USERS["计划员"])
        with self.assertRaises(frappe.ValidationError):
            generate_pr_for_tracker(t1)

        rogue_mr = frappe.get_doc(
            {
                "doctype": "Material Request",
                "material_request_type": "Purchase",
                "company": self.company,
                "transaction_date": nowdate(),
                "schedule_date": so_delivery_1,
                "epower_so_line_tracker": t1,
                "items": [
                    {
                        "item_code": self.rm_steel,
                        "qty": 5,
                        "schedule_date": so_delivery_1,
                        "warehouse": self.warehouse,
                    }
                ],
            }
        )
        with self.assertRaises(frappe.ValidationError):
            rogue_mr.insert()

        # Non-planner roles cannot generate PR even after BOM approval
        frappe.set_user(TEST_USERS["研发工程"])
        submit_spec_confirmation(t1, remark="符方通过")
        frappe.set_user(TEST_USERS["研发项目"])
        submit_sample_confirmation(t1, remark="样板通过")
        frappe.set_user(TEST_USERS["工程文员"])
        approve_material_release(t1, note="物料放行通过")
        frappe.set_user(TEST_USERS["结构工程师"])
        submit_bom_for_review(bom_1, revision_note="初版BOM提交")
        frappe.set_user(TEST_USERS["研发主管"])
        approve_bom(bom_1)

        self._advance_tracker_to_approved_bom(t2, [{"item_code": self.rm_screw, "qty": 2.0}])

        for bad_role in ("销售跟单", "开发采购", "执行采购"):
            frappe.set_user(TEST_USERS[bad_role])
            with self.assertRaises(frappe.PermissionError):
                generate_pr_for_tracker(t1)

        # Line 1 with blank required_date falls back to SO delivery_date
        frappe.set_user(TEST_USERS["计划员"])
        pr1_res = generate_pr_for_tracker(t1, required_date="")
        self.assertFalse(pr1_res["materials_ready"])
        self.assertEqual(pr1_res["required_date"], so_delivery_1)
        self.assertEqual(pr1_res["current_stage"], STAGE_PENDING_PRICING)
        mr1 = frappe.get_doc("Material Request", pr1_res["material_request"])
        self.assertEqual(str(mr1.schedule_date), so_delivery_1)

        # Duplicate PR generation is blocked
        with self.assertRaises(frappe.ValidationError):
            generate_pr_for_tracker(t1)

        # Line 2 with explicit planner required_date uses planner's date
        custom_req_date = add_days(nowdate(), 10)
        pr2_res = generate_pr_for_tracker(t2, required_date=custom_req_date)
        self.assertEqual(pr2_res["required_date"], custom_req_date)
        mr2 = frappe.get_doc("Material Request", pr2_res["material_request"])
        self.assertEqual(str(mr2.schedule_date), custom_req_date)

    def test_net_shortage_reads_native_stock_entry_bin_and_on_time_po_and_short_circuits(
        self,
    ) -> None:
        frappe.set_user("Administrator")
        item_a = self._ensure_item(
            "TEST-NS-ITEM-A-" + frappe.generate_hash(length=6), "净缺口测试板材A"
        )
        item_b = self._ensure_item(
            "TEST-NS-ITEM-B-" + frappe.generate_hash(length=6), "净缺口测试标准件B"
        )
        item_c = self._ensure_item(
            "TEST-NS-ITEM-C-" + frappe.generate_hash(length=6), "齐料测试标准件C"
        )
        isolated_wh = self._create_isolated_warehouse("Epower NetShortage Test WH")
        stock_adj_account = frappe.db.get_value(
            "Account",
            {"company": self.company, "account_type": "Stock Adjustment", "is_group": 0},
            "name",
        )

        # Record opening stock via native ERPNext Stock Entry (Material Receipt) -> Bin.actual_qty
        se = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "stock_entry_type": "Material Receipt",
                "company": self.company,
                "posting_date": nowdate(),
                "items": [
                    {
                        "item_code": item_a,
                        "qty": 30,
                        "t_warehouse": isolated_wh,
                        "basic_rate": 10,
                        **({"expense_account": stock_adj_account} if stock_adj_account else {}),
                    },
                    {
                        "item_code": item_b,
                        "qty": 200,
                        "t_warehouse": isolated_wh,
                        "basic_rate": 2,
                        **({"expense_account": stock_adj_account} if stock_adj_account else {}),
                    },
                    {
                        "item_code": item_c,
                        "qty": 100,
                        "t_warehouse": isolated_wh,
                        "basic_rate": 5,
                        **({"expense_account": stock_adj_account} if stock_adj_account else {}),
                    },
                ],
            }
        )
        se.insert(ignore_permissions=True)
        se.submit()

        # Verify Bin.actual_qty populated natively
        bin_qty_a = float(
            frappe.db.get_value(
                "Bin", {"item_code": item_a, "warehouse": isolated_wh}, "actual_qty"
            )
            or 0
        )
        self.assertGreaterEqual(bin_qty_a, 30.0)

        req_date = add_days(nowdate(), 14)
        if not frappe.db.exists(
            "Item Price",
            {
                "item_code": item_a,
                "price_list": self.buying_price_list,
                "buying": 1,
                "supplier": self.supplier,
            },
        ):
            frappe.get_doc(
                {
                    "doctype": "Item Price",
                    "item_code": item_a,
                    "price_list": self.buying_price_list,
                    "buying": 1,
                    "supplier": self.supplier,
                    "currency": "CNY",
                    "price_list_rate": 10.0,
                }
            ).insert(ignore_permissions=True)

        # Create two open submitted POs for item_a: one on-time (+15), one late (+50 after req_date)
        on_time_po = frappe.get_doc(
            {
                "doctype": "Purchase Order",
                "supplier": self.supplier,
                "company": self.company,
                "transaction_date": nowdate(),
                "schedule_date": add_days(nowdate(), 10),
                "buying_price_list": self.buying_price_list,
                "items": [
                    {
                        "item_code": item_a,
                        "qty": 15,
                        "rate": 10,
                        "schedule_date": add_days(nowdate(), 10),
                        "warehouse": isolated_wh,
                    }
                ],
            }
        )
        on_time_po.insert(ignore_permissions=True)
        on_time_po.flags.mute_emails = True
        on_time_po.submit()

        late_po = frappe.get_doc(
            {
                "doctype": "Purchase Order",
                "supplier": self.supplier,
                "company": self.company,
                "transaction_date": nowdate(),
                "schedule_date": add_days(nowdate(), 25),
                "buying_price_list": self.buying_price_list,
                "items": [
                    {
                        "item_code": item_a,
                        "qty": 50,
                        "rate": 10,
                        "schedule_date": add_days(nowdate(), 25),
                        "warehouse": isolated_wh,
                    }
                ],
            }
        )
        late_po.insert(ignore_permissions=True)
        late_po.flags.mute_emails = True
        late_po.submit()

        # Line 1: item_a (gross 50*2=100 -> shortage 100-30-15=55) & item_b (gross 50 -> shortage 0)
        # Line 2: item_c (gross 80*1=80 <= 100 stock -> all 0 -> 齐料完成)
        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()
        trackers = list_so_line_trackers(sales_order=so.name)
        t1 = trackers[0]["name"]
        t2 = trackers[1]["name"]

        self._advance_tracker_to_approved_bom(
            t1,
            [
                {"item_code": item_a, "qty": 2.0},
                {"item_code": item_b, "qty": 1.0},
            ],
        )
        self._advance_tracker_to_approved_bom(t2, [{"item_code": item_c, "qty": 1.0}])

        frappe.set_user(TEST_USERS["计划员"])
        pr_res = generate_pr_for_tracker(t1, required_date=req_date)
        self.assertFalse(pr_res["materials_ready"])
        self.assertEqual(len(pr_res["shortage_lines"]), 1)
        shortage_a = pr_res["shortage_lines"][0]
        self.assertEqual(shortage_a["item_code"], item_a)
        self.assertAlmostEqual(float(shortage_a["gross_qty"]), 100.0)
        self.assertAlmostEqual(float(shortage_a["available_qty"]), 30.0)
        self.assertAlmostEqual(float(shortage_a["on_time_ordered_qty"]), 15.0)
        self.assertAlmostEqual(float(shortage_a["net_shortage"]), 55.0)

        mr_doc = frappe.get_doc("Material Request", pr_res["material_request"])
        self.assertEqual([r.item_code for r in mr_doc.items], [item_a])
        self.assertAlmostEqual(float(mr_doc.items[0].qty), 55.0)

        # Line 2: zero net shortage -> short-circuit to 齐料完成 with zero Material Request created
        mr_count_before = frappe.db.count("Material Request", {"epower_so_line_tracker": t2})
        ready_res = generate_pr_for_tracker(t2, required_date=req_date)
        self.assertTrue(ready_res["materials_ready"])
        self.assertIsNone(ready_res["material_request"])
        self.assertEqual(ready_res["current_stage"], STAGE_MATERIALS_READY)
        self.assertEqual(
            frappe.db.count("Material Request", {"epower_so_line_tracker": t2}),
            mr_count_before,
        )

    def test_sourcing_pricing_reference_hard_po_gate_supplier_split_merge_and_submit(
        self,
    ) -> None:
        frappe.set_user("Administrator")
        item_1 = self._ensure_item("TEST-PR-ITEM-1", "核价测试铝板1")
        item_2 = self._ensure_item("TEST-PR-ITEM-2", "核价测试铜套2")
        item_3 = self._ensure_item("TEST-PR-ITEM-3", "核价测试弹簧3")

        # Historical buying Item Price exists ONLY as read-only reference
        frappe.get_doc(
            {
                "doctype": "Item Price",
                "item_code": item_1,
                "price_list": self.buying_price_list,
                "buying": 1,
                "supplier": self.supplier,
                "currency": "CNY",
                "price_list_rate": 9.9,
            }
        ).insert(ignore_permissions=True)

        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()
        trackers = list_so_line_trackers(sales_order=so.name)
        t1 = trackers[0]["name"]
        t2 = trackers[1]["name"]

        self._advance_tracker_to_approved_bom(
            t1,
            [
                {"item_code": item_1, "qty": 1.0},
                {"item_code": item_2, "qty": 2.0},
                {"item_code": item_3, "qty": 1.0},
            ],
        )
        self._advance_tracker_to_approved_bom(t2, [{"item_code": item_1, "qty": 1.0}])

        frappe.set_user(TEST_USERS["计划员"])
        generate_pr_for_tracker(t1)
        generate_pr_for_tracker(t2)

        # 开发采购 sees historical reference price (9.9); confirmed_rate remains None
        frappe.set_user(TEST_USERS["开发采购"])
        wb = get_pr_pricing_workbench(t1)
        wb_item1 = next(row for row in wb["items"] if row["item_code"] == item_1)
        self.assertIsNone(wb_item1["confirmed_rate"])
        self.assertTrue(
            any(abs(float(ref["rate"]) - 9.9) < 1e-6 for ref in wb_item1["historical_prices"])
        )

        # Hard gate: 执行采购 cannot convert PR to PO before prices & suppliers are confirmed
        frappe.set_user(TEST_USERS["执行采购"])
        with self.assertRaises(frappe.ValidationError):
            convert_pr_to_purchase_orders(tracker_name=t1)
        blocked_detail = get_so_line_tracker_detail(t1)
        self.assertIn("禁止执行采购", blocked_detail["blocking_reason"])
        self.assertEqual(blocked_detail["current_stage"], STAGE_PENDING_PRICING)

        # Non-sourcing roles cannot record pricing; invalid price or empty supplier rejected
        with self.assertRaises(frappe.PermissionError):
            record_pr_item_pricing(
                t1,
                [
                    {
                        "item_code": item_1,
                        "currency": self.currency,
                        "unit_price": 12.0,
                        "supplier": self.supplier,
                    }
                ],
            )

        frappe.set_user(TEST_USERS["开发采购"])
        with self.assertRaises(frappe.ValidationError):
            record_pr_item_pricing(
                t1,
                [
                    {
                        "item_code": item_1,
                        "currency": self.currency,
                        "unit_price": 0,
                        "supplier": self.supplier,
                    }
                ],
            )
        with self.assertRaises(frappe.ValidationError):
            record_pr_item_pricing(
                t1,
                [
                    {
                        "item_code": item_1,
                        "currency": self.currency,
                        "unit_price": 12.0,
                        "supplier": "  ",
                    }
                ],
            )

        for invalid_currency in ("USD" if self.currency != "USD" else "CNY", ""):
            with self.assertRaisesRegex(frappe.ValidationError, "币种"):
                record_pr_item_pricing(
                    t1,
                    [
                        {
                            "item_code": item_1,
                            "unit_price": 12,
                            "supplier": self.supplier,
                            "currency": invalid_currency,
                        },
                    ],
                )
        # Partial pricing keeps tracker in 待单价录入
        partial_res = record_pr_item_pricing(
            t1,
            [
                {
                    "item_code": item_1,
                    "currency": self.currency,
                    "unit_price": 12.5,
                    "supplier": self.supplier,
                }
            ],
        )
        self.assertFalse(partial_res["is_ready"])
        self.assertEqual(partial_res["current_stage"], STAGE_PENDING_PRICING)
        self.assertEqual(partial_res["pricing_status"], PRICING_PENDING)

        # Complete pricing on t1: item_1 & item_3 -> supplier A, item_2 -> supplier B
        full_res = record_pr_item_pricing(
            t1,
            [
                {
                    "item_code": item_2,
                    "currency": self.currency,
                    "unit_price": 25.0,
                    "supplier": self.supplier_2,
                },
                {
                    "item_code": item_3,
                    "currency": self.currency,
                    "unit_price": 8.0,
                    "supplier": self.supplier,
                },
            ],
        )
        self.assertTrue(full_res["is_ready"])
        self.assertEqual(full_res["current_stage"], STAGE_PENDING_PO)
        self.assertEqual(full_res["pricing_status"], PRICING_READY)

        # Direct PO with zero rate or linked to an unpriced PR line is hard-blocked
        frappe.set_user(TEST_USERS["执行采购"])
        mr1 = frappe.get_doc(
            "Material Request", frappe.get_value("SO Line Tracker", t1, "material_request")
        )
        mr2 = frappe.get_doc(
            "Material Request", frappe.get_value("SO Line Tracker", t2, "material_request")
        )
        zero_rate_po = frappe.get_doc(
            {
                "doctype": "Purchase Order",
                "supplier": self.supplier_2,
                "company": self.company,
                "transaction_date": nowdate(),
                "schedule_date": add_days(nowdate(), 7),
                "buying_price_list": self.buying_price_list,
                "items": [
                    {
                        "item_code": self.rm_gasket,
                        "qty": 5,
                        "rate": 0.0,
                        "schedule_date": add_days(nowdate(), 7),
                        "warehouse": self.warehouse,
                    }
                ],
            }
        )
        zero_rate_po.insert(ignore_permissions=True)
        with self.assertRaises(frappe.ValidationError):
            zero_rate_po.submit()

        bypass_pr_po = frappe.get_doc(
            {
                "doctype": "Purchase Order",
                "supplier": self.supplier,
                "company": self.company,
                "transaction_date": nowdate(),
                "schedule_date": add_days(nowdate(), 7),
                "buying_price_list": self.buying_price_list,
                "epower_so_line_tracker": t2,
                "epower_source_material_request": mr2.name,
                "items": [
                    {
                        "item_code": mr2.items[0].item_code,
                        "qty": mr2.items[0].qty,
                        "rate": 15.0,
                        "schedule_date": add_days(nowdate(), 7),
                        "warehouse": self.warehouse,
                    }
                ],
            }
        )
        with self.assertRaises(frappe.ValidationError):
            bypass_pr_po.insert(ignore_permissions=True)

        # Supplier-based PO split on t1: 2 POs (Supplier A gets 2 items, Supplier B gets 1 item)
        conv_res = convert_pr_to_purchase_orders(tracker_name=t1)
        created_pos = conv_res["purchase_orders"]
        self.assertEqual(len(created_pos), 2)
        by_sup = {po["supplier"]: po for po in created_pos}
        self.assertEqual(by_sup[self.supplier]["item_count"], 2)
        self.assertEqual(by_sup[self.supplier_2]["item_count"], 1)

        # Duplicate conversion blocked
        with self.assertRaises(frappe.ValidationError):
            convert_pr_to_purchase_orders(tracker_name=t1)

        # Submit PO 1 -> tracker stays in 待执行采购 listing remaining PO 2; verify zero emails sent
        email_count_before = frappe.db.count("Email Queue")
        submit_purchase_order(by_sup[self.supplier]["name"])
        mid_detail = get_so_line_tracker_detail(t1)
        self.assertEqual(mid_detail["current_stage"], STAGE_PENDING_PO)
        self.assertIn(by_sup[self.supplier_2]["name"], mid_detail["blocking_reason"])

        # Submit PO 2 -> advances to 采购完成 with both POs linked and zero Email Queue entries
        submit_purchase_order(by_sup[self.supplier_2]["name"])
        self.assertEqual(frappe.db.count("Email Queue"), email_count_before)
        done_detail = get_so_line_tracker_detail(t1)
        self.assertEqual(done_detail["current_stage"], STAGE_PO_COMPLETED)
        self.assertEqual(
            set(done_detail["linked_documents"]["purchase_orders"]),
            {by_sup[self.supplier]["name"], by_sup[self.supplier_2]["name"]},
        )

        # Multi-PR merge test on t2 + a third tracker sharing self.supplier
        frappe.set_user("Administrator")
        item_4 = self._ensure_item("TEST-PR-ITEM-4", "核价测试垫圈4")
        frappe.set_user(TEST_USERS["销售跟单"])
        so_extra = self._create_and_submit_two_line_so()
        t_extra = list_so_line_trackers(sales_order=so_extra.name)[0]["name"]
        self._advance_tracker_to_approved_bom(t_extra, [{"item_code": item_4, "qty": 1.0}])
        frappe.set_user(TEST_USERS["计划员"])
        generate_pr_for_tracker(t_extra)

        frappe.set_user(TEST_USERS["开发采购"])
        record_pr_item_pricing(
            t2,
            [
                {
                    "item_code": item_1,
                    "currency": self.currency,
                    "unit_price": 12.5,
                    "supplier": self.supplier,
                }
            ],
        )
        record_pr_item_pricing(
            t_extra,
            [
                {
                    "item_code": item_4,
                    "currency": self.currency,
                    "unit_price": 8.0,
                    "supplier": self.supplier,
                }
            ],
        )

        frappe.set_user(TEST_USERS["执行采购"])
        merged_conv = convert_pr_to_purchase_orders(tracker_names=[t2, t_extra])
        self.assertEqual(len(merged_conv["purchase_orders"]), 1)
        merged_po_name = merged_conv["purchase_orders"][0]["name"]
        self.assertEqual(merged_conv["purchase_orders"][0]["item_count"], 2)

        submit_purchase_orders([merged_po_name])
        self.assertEqual(get_so_line_tracker_detail(t2)["current_stage"], STAGE_PO_COMPLETED)
        self.assertEqual(get_so_line_tracker_detail(t_extra)["current_stage"], STAGE_PO_COMPLETED)

        self.assertEqual(len(mr1.items), 3)

    def test_procurement_apis_and_docs_strictly_hide_prices_and_po_amounts_for_non_purchasing_roles(
        self,
    ) -> None:
        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()
        t1 = list_so_line_trackers(sales_order=so.name)[0]["name"]
        self._advance_tracker_to_approved_bom(t1, [{"item_code": self.rm_steel, "qty": 1.0}])

        frappe.set_user(TEST_USERS["计划员"])
        generate_pr_for_tracker(t1)

        frappe.set_user(TEST_USERS["开发采购"])
        record_pr_item_pricing(
            t1,
            [
                {
                    "item_code": self.rm_steel,
                    "currency": self.currency,
                    "unit_price": 47.35,
                    "supplier": self.supplier,
                }
            ],
        )

        frappe.set_user(TEST_USERS["执行采购"])
        conv = convert_pr_to_purchase_orders(tracker_name=t1)
        po_name = conv["purchase_orders"][0]["name"]
        submit_purchase_order(po_name)

        non_purchasing = tuple(role for role in BUSINESS_ROLES if role not in PURCHASING_ROLES)
        for role in non_purchasing:
            frappe.set_user(TEST_USERS[role])
            with self.assertRaises(frappe.PermissionError):
                get_pr_pricing_workbench(t1)

            proc_detail = get_procurement_detail(t1)
            self._assert_no_sensitive_keys(proc_detail)
            self.assertNotIn("47.35", str(proc_detail))
            self.assertEqual(len(proc_detail["purchase_orders"]), 1)

            tracker_detail = get_so_line_tracker_detail(t1)
            self._assert_no_sensitive_keys(tracker_detail)
            self.assertNotIn("47.35", str(tracker_detail))

            tracker_list = list_so_line_trackers(sales_order=so.name)
            self._assert_no_sensitive_keys(tracker_list)
            self.assertNotIn("47.35", str(tracker_list))

            with self.assertRaises(frappe.PermissionError):
                frappe.get_list("Purchase Order", filters={"name": po_name})
            with self.assertRaises(frappe.PermissionError):
                frappe.get_list("Item Price", filters={"buying": 1})

        for role in ("开发采购", "执行采购", "System Manager"):
            frappe.set_user(TEST_USERS[role])
            wb = get_pr_pricing_workbench(t1)
            self.assertAlmostEqual(float(wb["items"][0]["confirmed_rate"]), 47.35)
            proc_detail = get_procurement_detail(t1)
            self.assertAlmostEqual(float(proc_detail["items"][0]["confirmed_rate"]), 47.35)
            self.assertGreater(float(proc_detail["purchase_orders"][0]["grand_total"]), 0.0)

    def _configure_reminder_settings(
        self,
        *,
        outbound_enabled: int,
        interval_minutes: int = 30,
        escalation_minutes: int = 240,
        work_hours_enabled: int = 1,
        work_start: str = "09:00",
        work_end: str = "18:30",
        max_retries: int = 2,
    ) -> None:
        frappe.set_user("Administrator")
        settings = frappe.get_single("SO Reminder Settings")
        settings.outbound_enabled = outbound_enabled
        settings.remind_interval_minutes = interval_minutes
        settings.escalation_threshold_minutes = escalation_minutes
        settings.work_hours_enabled = work_hours_enabled
        settings.work_start_time = work_start
        settings.work_end_time = work_end
        settings.max_retries = max_retries
        settings.smtp_enabled = 1
        settings.wecom_enabled = 1
        settings.escalation_emails = "director@epower.local"
        settings.escalation_wecom_webhook = (
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=esc"
        )
        for row in settings.role_routes or []:
            row.enabled = 1
            row.smtp_emails = f"{row.role}@epower.local"
            row.wecom_webhook = f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={row.role}"
        settings.save(ignore_permissions=True)

    def _deactivate_all_active_timers(self) -> None:
        frappe.db.sql("UPDATE `tabSO Reminder Timer` SET is_active = 0 WHERE is_active = 1")

    def _anchor_active_timers(
        self,
        tracker_name: str,
        *,
        entered_at: datetime,
        interval_minutes: int = 30,
    ) -> list[str]:
        names = frappe.get_all(
            "SO Reminder Timer",
            filters={"so_line_tracker": tracker_name, "is_active": 1},
            pluck="name",
        )
        for name in names:
            frappe.db.set_value(
                "SO Reminder Timer",
                name,
                {
                    "entered_at": entered_at,
                    "next_remind_at": entered_at + timedelta(minutes=interval_minutes),
                    "remind_count": 0,
                    "is_escalated": 0,
                    "escalated_at": None,
                },
            )
        return [str(n) for n in names]

    def test_independent_so_line_timers_staggered_firing_and_transition_reset(self) -> None:
        self._deactivate_all_active_timers()
        self._configure_reminder_settings(
            outbound_enabled=1,
            interval_minutes=30,
            work_hours_enabled=0,
        )
        t0 = datetime(2026, 12, 13, 10, 0, 0)
        t_so2 = t0 + timedelta(minutes=15)

        frappe.set_user(TEST_USERS["销售跟单"])
        so1 = self._create_and_submit_two_line_so()
        so2 = self._create_and_submit_two_line_so()
        t1_so1 = list_so_line_trackers(sales_order=so1.name)[0]["name"]
        t1_so2 = list_so_line_trackers(sales_order=so2.name)[0]["name"]
        # Close line-2 timers of both SOs so assertions focus cleanly on line-1 staggered timers
        for other_t in (
            list_so_line_trackers(sales_order=so1.name)[1]["name"],
            list_so_line_trackers(sales_order=so2.name)[1]["name"],
        ):
            for timer_name in frappe.get_all(
                "SO Reminder Timer", filters={"so_line_tracker": other_t}, pluck="name"
            ):
                frappe.db.set_value("SO Reminder Timer", timer_name, "is_active", 0)

        self._anchor_active_timers(t1_so1, entered_at=t0, interval_minutes=30)
        self._anchor_active_timers(t1_so2, entered_at=t_so2, interval_minutes=30)

        smtp_rec = InMemoryRecorderChannel(channel_name=CHANNEL_SMTP)
        wecom_rec = InMemoryRecorderChannel(channel_name=CHANNEL_WECOM)
        channels = {CHANNEL_SMTP: smtp_rec, CHANNEL_WECOM: wecom_rec}

        # At t0 + 30 min: ONLY SO-1 fires (符方 + 样板确认 = 2 independent records), zero SO-2
        frappe.set_user("Administrator")
        res1 = scan_and_dispatch_due_reminders(now=t0 + timedelta(minutes=30), channels=channels)
        self.assertEqual(res1["reminded"], 2)
        self.assertTrue(all(r.message.sales_order == so1.name for r in smtp_rec.sent_records))
        self.assertTrue(all(r.message.sales_order == so1.name for r in wecom_rec.sent_records))

        # At t0 + 45 min: ONLY SO-2 fires independently (never merged with SO-1)
        res2 = scan_and_dispatch_due_reminders(now=t0 + timedelta(minutes=45), channels=channels)
        self.assertEqual(res2["reminded"], 2)
        so2_smtp = [r for r in smtp_rec.sent_records if r.message.sales_order == so2.name]
        self.assertEqual(len(so2_smtp), 2)

        # Complete 符方 on SO-1 line 1 -> 符方 timer closes, 样板确认 timer stays active
        frappe.set_user(TEST_USERS["研发工程"])
        submit_spec_confirmation(t1_so1, remark="符方完成")
        active_after_spec = frappe.get_all(
            "SO Reminder Timer",
            filters={"so_line_tracker": t1_so1, "is_active": 1},
            fields=["name", "node_key"],
        )
        self.assertEqual([r["node_key"] for r in active_after_spec], ["sample_confirm"])

        # Complete 样板确认 -> enters 待物料放行; test secondary stale check on a stale active timer
        frappe.set_user(TEST_USERS["研发项目"])
        submit_sample_confirmation(t1_so1, remark="样板完成")
        self._anchor_active_timers(
            t1_so1, entered_at=t0 + timedelta(minutes=46), interval_minutes=30
        )
        stale_dummy = frappe.get_doc(
            {
                "doctype": "SO Reminder Timer",
                "so_line_tracker": t1_so1,
                "sales_order": so1.name,
                "sales_order_item": frappe.db.get_value(
                    "SO Line Tracker", t1_so1, "sales_order_item"
                ),
                "so_item_idx": 1,
                "item_code": self.fg_item_1,
                "node_key": "spec_confirm",
                "node_label": "符方确认",
                "owner_role": "研发工程",
                "reset_token": "stale-token",
                "entered_at": t0,
                "next_remind_at": t0 + timedelta(minutes=30),
                "is_active": 1,
            }
        )
        stale_dummy.insert(ignore_permissions=True)

        smtp_count_before = len(smtp_rec.sent_records)
        frappe.set_user("Administrator")
        stale_res = scan_and_dispatch_due_reminders(
            now=t0 + timedelta(minutes=50), channels=channels
        )
        self.assertGreaterEqual(stale_res["closed_stale"], 1)
        self.assertEqual(len(smtp_rec.sent_records), smtp_count_before)
        self.assertEqual(
            int(frappe.db.get_value("SO Reminder Timer", stale_dummy.name, "is_active")), 0
        )

        # Return to R&D resets timers back to 样板确认
        frappe.set_user(TEST_USERS["工程文员"])
        return_material_release(t1_so1, reason="补拍照片", target="sample")
        active_after_return = frappe.get_all(
            "SO Reminder Timer",
            filters={"so_line_tracker": t1_so1, "is_active": 1},
            pluck="node_key",
        )
        self.assertEqual(active_after_return, ["sample_confirm"])

    def test_reminder_master_switch_work_hours_silence_and_240min_escalation(self) -> None:
        self._deactivate_all_active_timers()
        # 1. Default global kill switch OFF -> archives internally, zero external dispatch
        self._configure_reminder_settings(
            outbound_enabled=0,
            interval_minutes=30,
            escalation_minutes=240,
            work_hours_enabled=1,
            work_start="09:00",
            work_end="18:30",
        )
        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()
        t1 = list_so_line_trackers(sales_order=so.name)[0]["name"]
        t2 = list_so_line_trackers(sales_order=so.name)[1]["name"]
        for timer_name in frappe.get_all(
            "SO Reminder Timer", filters={"so_line_tracker": t2}, pluck="name"
        ):
            frappe.db.set_value("SO Reminder Timer", timer_name, "is_active", 0)

        # Advance t1 to 待BOM起草与审核 -> BOM_V1 submitted for 研发主管 review
        frappe.set_user(TEST_USERS["研发工程"])
        submit_spec_confirmation(t1, remark="ok")
        frappe.set_user(TEST_USERS["研发项目"])
        submit_sample_confirmation(t1, remark="ok")
        frappe.set_user(TEST_USERS["工程文员"])
        approve_material_release(t1, note="ok")
        frappe.set_user(TEST_USERS["结构工程师"])
        bom_v1 = str(
            create_bom_draft_for_tracker(t1, items=[{"item_code": self.rm_steel, "qty": 2.0}])[
                "bom_name"
            ]
        )
        # Creating draft BOM must keep bom_draft timer active (not mark close_stale)
        draft_timers = frappe.get_all(
            "SO Reminder Timer",
            filters={"so_line_tracker": t1, "is_active": 1},
            pluck="node_key",
        )
        self.assertEqual(draft_timers, ["bom_draft"])
        submit_bom_for_review(bom_v1, revision_note="初版")

        entered = datetime(2026, 12, 13, 10, 0, 0)
        self._anchor_active_timers(t1, entered_at=entered, interval_minutes=30)

        smtp_rec = InMemoryRecorderChannel(channel_name=CHANNEL_SMTP)
        wecom_rec = InMemoryRecorderChannel(channel_name=CHANNEL_WECOM)
        channels = {CHANNEL_SMTP: smtp_rec, CHANNEL_WECOM: wecom_rec}

        frappe.set_user("Administrator")
        off_res = scan_and_dispatch_due_reminders(
            now=entered + timedelta(minutes=30), channels=channels
        )
        self.assertEqual(off_res["reminded"], 1)
        self.assertEqual(len(smtp_rec.sent_records), 0)
        self.assertEqual(len(wecom_rec.sent_records), 0)
        archived_logs = frappe.get_all(
            "SO Reminder Log",
            filters={"so_line_tracker": t1, "delivery_status": STATUS_ARCHIVED},
            fields=["channel", "log_type"],
        )
        self.assertEqual(len(archived_logs), 1)
        self.assertEqual(archived_logs[0]["channel"], CHANNEL_INTERNAL)

        # 2. Enable outbound + work-hours silence: 19:00 due timer defers to next day 09:00
        self._configure_reminder_settings(
            outbound_enabled=1,
            interval_minutes=30,
            escalation_minutes=240,
            work_hours_enabled=1,
            work_start="09:00",
            work_end="18:30",
        )
        active_timer = frappe.db.get_value(
            "SO Reminder Timer", {"so_line_tracker": t1, "is_active": 1}, "name"
        )
        frappe.db.set_value(
            "SO Reminder Timer", active_timer, "next_remind_at", datetime(2026, 12, 13, 19, 0, 0)
        )
        sil_res = scan_and_dispatch_due_reminders(
            now=datetime(2026, 12, 13, 19, 0, 0), channels=channels
        )
        self.assertEqual(sil_res["silenced"], 1)
        self.assertEqual(len(smtp_rec.sent_records), 0)
        self.assertEqual(
            frappe.db.get_value("SO Reminder Timer", active_timer, "next_remind_at"),
            datetime(2026, 12, 14, 9, 0, 0),
        )
        # Re-scanning overnight (even when >= 240m elapsed) must NOT log duplicate silence rows
        sil_repeat = scan_and_dispatch_due_reminders(
            now=datetime(2026, 12, 13, 19, 1, 0), channels=channels
        )
        self.assertEqual(sil_repeat["silenced"], 0)
        self.assertEqual(
            frappe.db.count(
                "SO Reminder Log", {"so_line_tracker": t1, "delivery_status": STATUS_SILENCED}
            ),
            1,
        )

        # 3. 240-min escalation with work_hours_enabled=0 fires once & keeps approval unchanged
        self._configure_reminder_settings(
            outbound_enabled=1,
            interval_minutes=30,
            escalation_minutes=240,
            work_hours_enabled=0,
        )
        frappe.db.set_value(
            "SO Reminder Timer", active_timer, "next_remind_at", datetime(2026, 12, 13, 14, 0, 0)
        )
        failed = scan_and_dispatch_due_reminders(
            now=datetime(2026, 12, 13, 14),
            channels={
                channel: InMemoryRecorderChannel(channel_name=channel, fail_attempts=100)
                for channel in (CHANNEL_SMTP, CHANNEL_WECOM)
            },
        )
        self.assertEqual(failed["escalated"], 0)
        self.assertEqual(failed["escalation_attempted"], 1)
        self.assertFalse(frappe.db.get_value("SO Reminder Timer", active_timer, "is_escalated"))
        esc_res = scan_and_dispatch_due_reminders(
            now=datetime(2026, 12, 13, 14, 0, 0), channels=channels
        )
        self.assertEqual(esc_res["escalated"], 1)
        self.assertEqual(
            int(frappe.db.get_value("SO Reminder Timer", active_timer, "is_escalated")), 1
        )
        self.assertTrue(
            frappe.db.exists(
                "SO Reminder Log", {"so_line_tracker": t1, "log_type": LOG_TYPE_ESCALATION}
            )
        )
        self.assertEqual(frappe.db.get_value("SO Line Tracker", t1, "bom_review_status"), "待审核")
        esc_records = [r for r in smtp_rec.sent_records if r.message.is_escalation]
        self.assertEqual(len(esc_records), 1)
        self.assertEqual(esc_records[0].targets, ("director@epower.local",))

        # 270 min does NOT fire escalation a second time
        scan_and_dispatch_due_reminders(now=datetime(2026, 12, 13, 14, 30, 0), channels=channels)
        self.assertEqual(len([r for r in smtp_rec.sent_records if r.message.is_escalation]), 1)

        # Rejecting BOM resets timer (new un-escalated timer for 结构工程师)
        frappe.set_user(TEST_USERS["研发主管"])
        reject_bom(bom_v1, reject_reason="需补充螺母")
        new_timer = frappe.db.get_value(
            "SO Reminder Timer",
            {"so_line_tracker": t1, "is_active": 1},
            ["name", "owner_role", "is_escalated"],
            as_dict=True,
        )
        self.assertEqual(new_timer["owner_role"], "结构工程师")
        self.assertEqual(int(new_timer["is_escalated"]), 0)

    def test_reminder_channels_retry_dedup_and_price_redaction(self) -> None:
        self._deactivate_all_active_timers()
        self._configure_reminder_settings(
            outbound_enabled=1,
            interval_minutes=30,
            escalation_minutes=240,
            work_hours_enabled=0,
            max_retries=2,
        )
        frappe.set_user("Administrator")
        rem_item = self._ensure_item("TEST-REM-MAT-01", "催办测试物料01")

        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()
        t1 = list_so_line_trackers(sales_order=so.name)[0]["name"]
        t2 = list_so_line_trackers(sales_order=so.name)[1]["name"]
        for timer_name in frappe.get_all(
            "SO Reminder Timer", filters={"so_line_tracker": t2}, pluck="name"
        ):
            frappe.db.set_value("SO Reminder Timer", timer_name, "is_active", 0)

        self._advance_tracker_to_approved_bom(t1, [{"item_code": rem_item, "qty": 1.0}])
        frappe.set_user(TEST_USERS["计划员"])
        generate_pr_for_tracker(t1)
        frappe.set_user(TEST_USERS["开发采购"])
        record_pr_item_pricing(
            t1,
            [
                {
                    "item_code": rem_item,
                    "currency": self.currency,
                    "unit_price": 63.45,
                    "supplier": self.supplier,
                }
            ],
        )

        entered = datetime(2026, 12, 13, 11, 0, 0)
        self._anchor_active_timers(t1, entered_at=entered, interval_minutes=30)

        # Simulate 1 transient failure on SMTP to test retry_count=1 logging + dedup
        smtp_rec = InMemoryRecorderChannel(channel_name=CHANNEL_SMTP, fail_attempts=1)
        wecom_rec = InMemoryRecorderChannel(channel_name=CHANNEL_WECOM)
        channels = {CHANNEL_SMTP: smtp_rec, CHANNEL_WECOM: wecom_rec}

        frappe.set_user("Administrator")
        scan_and_dispatch_due_reminders(now=entered + timedelta(minutes=30), channels=channels)
        self.assertEqual(len(smtp_rec.sent_records), 1)
        self.assertEqual(len(wecom_rec.sent_records), 1)

        # Verify retry_count logged and zero unit-price leakage anywhere in payloads or logs
        smtp_log = frappe.get_all(
            "SO Reminder Log",
            filters={"so_line_tracker": t1, "channel": CHANNEL_SMTP},
            fields=["delivery_status", "retry_count", "summary", "log_type"],
        )
        self.assertEqual(len(smtp_log), 1)
        self.assertEqual(smtp_log[0]["delivery_status"], STATUS_SENT)
        self.assertEqual(int(smtp_log[0]["retry_count"]), 1)
        self.assertEqual(smtp_log[0]["log_type"], LOG_TYPE_REMINDER)
        self.assertNotIn("63.45", str(smtp_rec.sent_records[0].rendered))
        self.assertNotIn("63.45", str(wecom_rec.sent_records[0].rendered))
        self.assertNotIn("63.45", str(smtp_log))

        # Re-running scan with same timer remind_count=0 (simulate reset race) is deduplicated
        active_timer = frappe.db.get_value(
            "SO Reminder Timer", {"so_line_tracker": t1, "is_active": 1}, "name"
        )
        frappe.db.set_value(
            "SO Reminder Timer",
            active_timer,
            {"remind_count": 0, "next_remind_at": entered + timedelta(minutes=30)},
        )
        scan_and_dispatch_due_reminders(now=entered + timedelta(minutes=30), channels=channels)
        self.assertEqual(len(smtp_rec.sent_records), 1)
        self.assertEqual(len(wecom_rec.sent_records), 1)

        # API permissions: business roles read logs; non-admin blocked from manual trigger
        frappe.set_user(TEST_USERS["销售跟单"])
        status_payload = get_reminder_status_for_tracker(t1)
        self.assertGreaterEqual(len(status_payload["timers"]), 1)
        self.assertGreaterEqual(len(status_payload["logs"]), 2)
        self.assertNotIn("63.45", str(status_payload))
        logs_list = list_reminder_logs(sales_order=so.name, tracker_name=t1)
        self.assertGreaterEqual(len(logs_list), 2)
        with self.assertRaises(frappe.PermissionError):
            trigger_reminder_scan_now()

        # Exercise the public scan with outbound disabled even on a later test date.
        self._configure_reminder_settings(outbound_enabled=0)
        frappe.set_user(TEST_USERS["System Manager"])
        manual_res = trigger_reminder_scan_now()
        self.assertIn("scanned", manual_res)

    def test_cross_order_supply_allocation_earmarked_po_and_release(self) -> None:
        frappe.set_user("Administrator")
        comp = self._ensure_item(
            "TEST-ALLOC-COMP-01-" + frappe.generate_hash(length=6), "共享分配测试钢材"
        )
        wh = self._create_isolated_warehouse("Epower Alloc Test WH")
        stock_adj_account = frappe.db.get_value(
            "Account",
            {"company": self.company, "account_type": "Stock Adjustment", "is_group": 0},
            "name",
        )
        # Seed 100 stock + 30 general on-time PO
        se = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "stock_entry_type": "Material Receipt",
                "company": self.company,
                "posting_date": nowdate(),
                "items": [
                    {
                        "item_code": comp,
                        "qty": 100,
                        "t_warehouse": wh,
                        "basic_rate": 10,
                        **({"expense_account": stock_adj_account} if stock_adj_account else {}),
                    }
                ],
            }
        )
        se.insert(ignore_permissions=True)
        se.submit()

        frappe.get_doc(
            {
                "doctype": "Item Price",
                "item_code": comp,
                "price_list": self.buying_price_list,
                "buying": 1,
                "supplier": self.supplier,
                "price_list_rate": 10,
            }
        ).insert(ignore_permissions=True)
        gen_po = frappe.get_doc(
            {
                "doctype": "Purchase Order",
                "supplier": self.supplier,
                "company": self.company,
                "transaction_date": nowdate(),
                "schedule_date": add_days(nowdate(), 5),
                "buying_price_list": self.buying_price_list,
                "items": [
                    {
                        "item_code": comp,
                        "qty": 30,
                        "rate": 10,
                        "schedule_date": add_days(nowdate(), 5),
                        "warehouse": wh,
                    }
                ],
            }
        )
        gen_po.insert(ignore_permissions=True)
        gen_po.flags.mute_emails = True
        gen_po.submit()

        def _make_single_line_so(qty: float) -> tuple[Any, str]:
            frappe.set_user(TEST_USERS["销售跟单"])
            so = frappe.get_doc(
                {
                    "doctype": "Sales Order",
                    "customer": self.customer,
                    "company": self.company,
                    "transaction_date": nowdate(),
                    "delivery_date": add_days(nowdate(), 14),
                    "selling_price_list": self.selling_price_list,
                    "items": [
                        {
                            "item_code": self.fg_item_1,
                            "qty": qty,
                            "rate": 120,
                            "delivery_date": add_days(nowdate(), 14),
                            "warehouse": self.warehouse,
                        }
                    ],
                }
            )
            so.insert()
            so.submit()
            trk = list_so_line_trackers(sales_order=so.name)[0]["name"]
            self._advance_tracker_to_approved_bom(trk, [{"item_code": comp, "qty": 1.0}])
            return so, trk

        so_a, t_a = _make_single_line_so(80.0)
        so_b, t_b = _make_single_line_so(80.0)
        so_c, t_c = _make_single_line_so(40.0)
        so_d, t_d = _make_single_line_so(50.0)

        # SO-A allocates 80 from 100 stock -> 齐料完成
        frappe.set_user(TEST_USERS["计划员"])
        res_a = generate_pr_for_tracker(t_a)
        self.assertTrue(res_a["materials_ready"])
        self.assertEqual(res_a["current_stage"], STAGE_MATERIALS_READY)
        self.assertEqual(
            frappe.db.count("SO Supply Allocation", {"so_line_tracker": t_a, "status": "已占用"}),
            1,
        )

        # SO-B sees only remaining 20 stock + 30 general PO -> net shortage 30 (NOT 齐料完成)
        prev_b = preview_net_shortage(t_b)
        self.assertFalse(prev_b["is_materials_ready"])
        self.assertAlmostEqual(float(prev_b["lines"][0]["available_qty"]), 20.0)
        self.assertAlmostEqual(float(prev_b["lines"][0]["on_time_ordered_qty"]), 30.0)
        self.assertAlmostEqual(float(prev_b["lines"][0]["net_shortage"]), 30.0)

        res_b = generate_pr_for_tracker(t_b)
        self.assertFalse(res_b["materials_ready"])
        self.assertAlmostEqual(float(res_b["shortage_lines"][0]["net_shortage"]), 30.0)

        # Price and submit SO-B's earmarked PO (30 qty)
        frappe.set_user(TEST_USERS["开发采购"])
        record_pr_item_pricing(
            t_b,
            [
                {
                    "item_code": comp,
                    "currency": self.currency,
                    "unit_price": 12.0,
                    "supplier": self.supplier,
                }
            ],
        )
        frappe.set_user(TEST_USERS["执行采购"])
        conv_b = convert_pr_to_purchase_orders(tracker_name=t_b)
        submit_purchase_order(conv_b["purchase_orders"][0]["name"])

        # SO-C must NOT reuse SO-A/B stock or SO-B earmarked PO -> 0 avail, 0 PO, 40 shortage
        frappe.set_user(TEST_USERS["计划员"])
        prev_c = preview_net_shortage(t_c)
        self.assertAlmostEqual(float(prev_c["lines"][0]["available_qty"]), 0.0)
        self.assertAlmostEqual(float(prev_c["lines"][0]["on_time_ordered_qty"]), 0.0)
        self.assertAlmostEqual(float(prev_c["lines"][0]["net_shortage"]), 40.0)

        # The general PO was part of the original PR calculation.
        frappe.set_user("Administrator")
        frappe.db.savepoint("lost_supply")
        try:
            frappe.get_doc("Purchase Order", conv_b["purchase_orders"][0]["name"]).cancel()
            frappe.get_doc("Purchase Order", gen_po.name).cancel()
            with self.assertRaisesRegex(frappe.ValidationError, "重新核算"):
                convert_pr_to_purchase_orders(tracker_name=t_b)
            self.assertEqual(preview_net_shortage(t_b)["lines"][0]["net_shortage"], 60)
            rebuilt = generate_pr_for_tracker(
                t_b, replace_material_request=res_b["material_request"]
            )
            self.assertEqual(rebuilt["shortage_lines"][0]["net_shortage"], 60)
            self.assertEqual(
                frappe.db.get_value("Material Request", res_b["material_request"], "docstatus"), 2
            )
        finally:
            frappe.db.rollback(save_point="lost_supply")

        # Cancel SO-A -> releases SO-A's 80 stock; SO-D (needs 50) now becomes 齐料完成
        frappe.set_user("Administrator")
        so_a.reload()
        so_a.cancel()
        self.assertEqual(
            frappe.db.count("SO Supply Allocation", {"so_line_tracker": t_a, "status": "已占用"}),
            0,
        )
        frappe.set_user(TEST_USERS["计划员"])
        res_d = generate_pr_for_tracker(t_d)
        self.assertTrue(res_d["materials_ready"])
        self.assertEqual(res_d["current_stage"], STAGE_MATERIALS_READY)

        # Cancel SO-B's PO and Material Request -> releases SO-B's supply allocation & reverts stage
        frappe.set_user("Administrator")
        frappe.get_doc("Purchase Order", conv_b["purchase_orders"][0]["name"]).cancel()
        frappe.get_doc("Material Request", res_b["material_request"]).cancel()
        self.assertEqual(
            frappe.db.count("SO Supply Allocation", {"so_line_tracker": t_b, "status": "已占用"}),
            0,
        )
        self.assertEqual(
            frappe.db.get_value("SO Line Tracker", t_b, "current_stage"), STAGE_PENDING_PR
        )

        # Only 50 stock left, so this line needs the general PO as well.
        _, t_e = _make_single_line_so(70)
        frappe.set_user(TEST_USERS["计划员"])
        self.assertTrue(generate_pr_for_tracker(t_e)["materials_ready"])
        frappe.set_user("Administrator")
        gen_po.reload()
        gen_po.cancel()
        self.assertEqual(get_so_line_tracker_detail(t_e)["current_stage"], STAGE_PENDING_PR)
        self.assertEqual(preview_net_shortage(t_e)["lines"][0]["net_shortage"], 20)

    def test_dedicated_receipt_and_return_do_not_free_earmarked_stock(self) -> None:
        from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt
        from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_return

        frappe.set_user("Administrator")
        code = self._ensure_item("TEST-RC-" + frappe.generate_hash(length=6), "专用收货")
        so = self._create_and_submit_two_line_so()
        first, other = [r["name"] for r in list_so_line_trackers(sales_order=so.name)]
        for name in (first, other):
            self._advance_tracker_to_approved_bom(name, [{"item_code": code, "qty": 1}])
        frappe.set_user("Administrator")
        generate_pr_for_tracker(first)
        record_pr_item_pricing(
            first,
            [
                {
                    "item_code": code,
                    "supplier": self.supplier,
                    "unit_price": 10,
                    "currency": self.currency,
                }
            ],
        )
        po = convert_pr_to_purchase_orders(tracker_name=first)["purchase_orders"][0]["name"]
        submit_purchase_order(po)
        for qty in (20, 30):
            receipt = make_purchase_receipt(po)
            receipt.items[0].qty = qty
            receipt.items[0].received_qty = qty
            receipt.insert()
            receipt.submit()
            with self.subTest(qty=qty):
                self.assertEqual(preview_net_shortage(other)["lines"][0]["available_qty"], 0)
        # Free stock must survive the return too. A frozen 50-unit reservation
        # would incorrectly consume this unrelated receipt after returning 30.
        extra = frappe.get_doc(
            {
                "doctype": "Stock Entry",
                "stock_entry_type": "Material Receipt",
                "company": self.company,
                "posting_date": nowdate(),
                "items": [
                    {"item_code": code, "qty": 7, "t_warehouse": self.warehouse, "basic_rate": 10}
                ],
            }
        )
        extra.insert()
        extra.submit()
        returned = make_purchase_return(receipt.name)
        returned.insert()
        returned.submit()
        self.assertEqual(preview_net_shortage(other)["lines"][0]["available_qty"], 7)
        returned.cancel()
        self.assertEqual(preview_net_shortage(other)["lines"][0]["available_qty"], 7)

    def test_cross_uom_so_qty_conversion_and_legacy_backfill(self) -> None:
        frappe.set_user("Administrator")
        if not frappe.db.exists("UOM", "Box"):
            frappe.get_doc({"doctype": "UOM", "uom_name": "Box"}).insert(ignore_permissions=True)
        if not frappe.db.exists("UOM", "Kg"):
            frappe.get_doc({"doctype": "UOM", "uom_name": "Kg"}).insert(ignore_permissions=True)

        fg_box = "TEST-FG-BOX-01"
        if not frappe.db.exists("Item", fg_box):
            item_group = self._ensure_tree_leaf(
                "Item Group",
                "item_group_name",
                "parent_item_group",
                "All Item Groups",
                "Test Finished Goods",
            )
            frappe.get_doc(
                {
                    "doctype": "Item",
                    "item_code": fg_box,
                    "item_name": "箱装成品测试",
                    "item_group": item_group,
                    "stock_uom": "Nos",
                    "is_stock_item": 1,
                    "uoms": [{"uom": "Box", "conversion_factor": 10.0}],
                }
            ).insert(ignore_permissions=True)

        rm_uom = self._ensure_item("TEST-RM-UOM-01", "单位换算测试原料")
        frappe.set_user(TEST_USERS["销售跟单"])
        so = frappe.get_doc(
            {
                "doctype": "Sales Order",
                "customer": self.customer,
                "company": self.company,
                "transaction_date": nowdate(),
                "delivery_date": add_days(nowdate(), 14),
                "selling_price_list": self.selling_price_list,
                "items": [
                    {
                        "item_code": fg_box,
                        "qty": 5,
                        "uom": "Box",
                        "conversion_factor": 10,
                        "rate": 500,
                        "delivery_date": add_days(nowdate(), 14),
                        "warehouse": self.warehouse,
                    }
                ],
            }
        )
        so.insert()
        so.submit()

        trk_name = list_so_line_trackers(sales_order=so.name)[0]["name"]
        trk_doc = frappe.get_doc("SO Line Tracker", trk_name)
        self.assertAlmostEqual(float(trk_doc.stock_qty), 50.0)
        self.assertEqual(trk_doc.stock_uom, "Nos")
        self.assertAlmostEqual(float(trk_doc.conversion_factor), 10.0)

        self._advance_tracker_to_approved_bom(trk_name, [{"item_code": rm_uom, "qty": 2.0}])
        frappe.set_user(TEST_USERS["计划员"])
        pr_res = generate_pr_for_tracker(trk_name)
        # 5 Box * 10 Nos/Box * 2 rm/Nos = 100 (NOT 5 * 2 = 10)
        self.assertAlmostEqual(float(pr_res["shortage_lines"][0]["gross_qty"]), 100.0)
        self.assertAlmostEqual(float(pr_res["shortage_lines"][0]["net_shortage"]), 100.0)

        # Simulate legacy row missing stock_qty/stock_uom/conversion_factor and run backfill
        from epower_erp.patches.v1_0.backfill_tracker_stock_uom import (
            execute as backfill_uom_execute,
        )

        frappe.set_user("Administrator")
        frappe.db.set_value(
            "SO Line Tracker",
            trk_name,
            {"stock_qty": 0, "stock_uom": "", "conversion_factor": 0},
        )
        backfill_uom_execute()
        trk_doc.reload()
        self.assertAlmostEqual(float(trk_doc.stock_qty), 50.0)
        self.assertEqual(trk_doc.stock_uom, "Nos")
        self.assertAlmostEqual(float(trk_doc.conversion_factor), 10.0)

    def test_po_cancel_syncs_tracker_and_allows_reconversion(self) -> None:
        frappe.set_user("Administrator")
        it_a = self._ensure_item("TEST-POCAN-A", "PO取消测试物料A")
        it_b = self._ensure_item("TEST-POCAN-B", "PO取消测试物料B")

        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()
        t1 = list_so_line_trackers(sales_order=so.name)[0]["name"]
        self._advance_tracker_to_approved_bom(
            t1,
            [{"item_code": it_a, "qty": 1.0}, {"item_code": it_b, "qty": 1.0}],
        )
        frappe.set_user(TEST_USERS["计划员"])
        generate_pr_for_tracker(t1)

        frappe.set_user(TEST_USERS["开发采购"])
        record_pr_item_pricing(
            t1,
            [
                {
                    "item_code": it_a,
                    "currency": self.currency,
                    "unit_price": 10.0,
                    "supplier": self.supplier,
                },
                {
                    "item_code": it_b,
                    "currency": self.currency,
                    "unit_price": 20.0,
                    "supplier": self.supplier_2,
                },
            ],
        )

        frappe.set_user(TEST_USERS["执行采购"])
        conv = convert_pr_to_purchase_orders(tracker_name=t1)
        by_sup = {p["supplier"]: p["name"] for p in conv["purchase_orders"]}
        po1 = by_sup[self.supplier]
        po2 = by_sup[self.supplier_2]
        submit_purchase_orders([po1, po2])
        self.assertEqual(get_so_line_tracker_detail(t1)["current_stage"], STAGE_PO_COMPLETED)

        # Cancel PO-2 -> tracker reverts to 待执行采购, linked_purchase_orders drops PO-2
        frappe.get_doc("Purchase Order", po2).cancel()
        after_cancel = get_so_line_tracker_detail(t1)
        self.assertEqual(after_cancel["current_stage"], STAGE_PENDING_PO)
        self.assertEqual(after_cancel["linked_documents"]["purchase_orders"], [po1])
        self.assertIn(po2, after_cancel["blocking_reason"])
        self.assertTrue(any(h["event_type"] == "采购订单取消" for h in after_cancel["history"]))

        # Re-converting creates only the uncovered PO for supplier_2
        reconv = convert_pr_to_purchase_orders(tracker_name=t1)
        self.assertEqual(len(reconv["purchase_orders"]), 1)
        po3 = reconv["purchase_orders"][0]["name"]
        self.assertEqual(reconv["purchase_orders"][0]["supplier"], self.supplier_2)
        submit_purchase_order(po3)
        final_detail = get_so_line_tracker_detail(t1)
        self.assertEqual(final_detail["current_stage"], STAGE_PO_COMPLETED)
        self.assertEqual(set(final_detail["linked_documents"]["purchase_orders"]), {po1, po3})

    # This test needs a real commit. Run before any transactional business fixtures.
    def test_00_po_gate_blocking_reason_persists_across_transaction_rollback(self) -> None:
        frappe.set_user("Administrator")
        rb_item = self._ensure_item("TEST-ROLLBACK-ITEM", "回滚保留阻塞原因测试料")
        frappe.set_user(TEST_USERS["销售跟单"])
        so = frappe.get_doc(
            {
                "doctype": "Sales Order",
                "customer": self.customer,
                "company": self.company,
                "transaction_date": nowdate(),
                "delivery_date": add_days(nowdate(), 14),
                "selling_price_list": self.selling_price_list,
                "items": [
                    {
                        "item_code": self.fg_item_1,
                        "qty": 5,
                        "rate": 100,
                        "delivery_date": add_days(nowdate(), 14),
                        "warehouse": self.warehouse,
                    }
                ],
            }
        )
        so.insert()
        so.submit()
        t_rb = list_so_line_trackers(sales_order=so.name)[0]["name"]
        self._advance_tracker_to_approved_bom(t_rb, [{"item_code": rb_item, "qty": 1.0}])
        frappe.set_user(TEST_USERS["计划员"])
        pr_res = generate_pr_for_tracker(t_rb)
        mr_name = pr_res["material_request"]
        bom_name = frappe.db.get_value("SO Line Tracker", t_rb, "active_bom")
        frappe.db.commit()

        try:
            frappe.set_user(TEST_USERS["执行采购"])
            with self.assertRaises(frappe.ValidationError):
                convert_pr_to_purchase_orders(tracker_name=t_rb)
            # Simulate HTTP request rollback on ValidationError
            frappe.db.rollback()

            persisted = get_so_line_tracker_detail(t_rb)
            self.assertIn("未指定供应商", persisted["blocking_reason"])
            self.assertIn("缺少有效采购单价", persisted["blocking_reason"])
            self.assertTrue(any(h["event_type"] == "执行采购拦截" for h in persisted["history"]))

            # Also verify direct Purchase Order insert gate blocker survives rollback
            frappe.db.set_value("SO Line Tracker", t_rb, "blocking_reason", "")
            frappe.db.commit()
            rogue_po = frappe.get_doc(
                {
                    "doctype": "Purchase Order",
                    "supplier": self.supplier,
                    "company": self.company,
                    "transaction_date": nowdate(),
                    "schedule_date": add_days(nowdate(), 7),
                    "buying_price_list": self.buying_price_list,
                    "epower_so_line_tracker": t_rb,
                    "epower_source_material_request": mr_name,
                    "items": [
                        {
                            "item_code": rb_item,
                            "qty": 5,
                            "rate": 10.0,
                            "schedule_date": add_days(nowdate(), 7),
                            "warehouse": self.warehouse,
                        }
                    ],
                }
            )
            with self.assertRaises(frappe.ValidationError):
                rogue_po.insert(ignore_permissions=True)
            frappe.db.rollback()
            persisted_po = get_so_line_tracker_detail(t_rb)
            self.assertIn("禁止执行采购", persisted_po["blocking_reason"])
            self.assertGreaterEqual(
                len([h for h in persisted_po["history"] if h["event_type"] == "执行采购拦截"]),
                2,
            )
        finally:
            frappe.set_user("Administrator")
            frappe.db.rollback()
            for alloc_name in frappe.get_all(
                "SO Supply Allocation", filters={"so_line_tracker": t_rb}, pluck="name"
            ):
                frappe.delete_doc(
                    "SO Supply Allocation", alloc_name, force=1, ignore_permissions=True
                )
            for timer_name in frappe.get_all(
                "SO Reminder Timer", filters={"so_line_tracker": t_rb}, pluck="name"
            ):
                frappe.delete_doc("SO Reminder Timer", timer_name, force=1, ignore_permissions=True)
            if mr_name and frappe.db.exists("Material Request", mr_name):
                mr_doc = frappe.get_doc("Material Request", mr_name)
                if mr_doc.docstatus == 1:
                    mr_doc.cancel()
                frappe.delete_doc("Material Request", mr_name, force=1, ignore_permissions=True)
            if frappe.db.exists("SO Line Tracker", t_rb):
                frappe.delete_doc("SO Line Tracker", t_rb, force=1, ignore_permissions=True)
            if bom_name and frappe.db.exists("BOM", bom_name):
                bom_doc = frappe.get_doc("BOM", bom_name)
                if bom_doc.docstatus == 1:
                    bom_doc.cancel()
                frappe.delete_doc("BOM", bom_name, force=1, ignore_permissions=True)
            if frappe.db.exists("Sales Order", so.name):
                so_doc = frappe.get_doc("Sales Order", so.name)
                if so_doc.docstatus == 1:
                    so_doc.cancel()
                frappe.delete_doc("Sales Order", so.name, force=1, ignore_permissions=True)
            frappe.db.commit()

    def test_early_rejection_and_release_have_independent_clocks(self) -> None:
        frappe.set_user(TEST_USERS["销售跟单"])
        so = self._create_and_submit_two_line_so()
        name = list_so_line_trackers(sales_order=so.name)[0]["name"]

        def active() -> dict[str, str]:
            return {
                r.node_key: r.name
                for r in frappe.get_all(
                    "SO Reminder Timer",
                    filters={"so_line_tracker": name, "is_active": 1},
                    fields=["name", "node_key"],
                )
            }

        upstream = active()
        frappe.set_user(TEST_USERS["结构工程师"])
        bom = create_bom_draft_for_tracker(name, items=[{"item_code": self.rm_steel, "qty": 2}])[
            "bom_name"
        ]
        submit_bom_for_review(bom, revision_note="提前审核")
        from epower_erp.controllers.reminders import backfill_active_timers

        original = frappe.get_doc("SO Line Tracker", name)
        sent = next(
            log.action_time
            for log in original.bom_review_logs
            if log.bom_name == bom and log.action == "提交审核"
        )
        frappe.db.set_value("SO Reminder Timer", active()["bom_review"], "is_active", 0)
        backfill_active_timers()
        self.assertEqual(
            frappe.db.get_value("SO Reminder Timer", active()["bom_review"], "entered_at"), sent
        )
        frappe.set_user(TEST_USERS["研发主管"])
        reject_bom(bom, reject_reason="修订单耗")
        revision = active()["bom_draft"]
        self.assertEqual(active(), {**upstream, "bom_draft": revision})
        frappe.set_user(TEST_USERS["研发工程"])
        submit_spec_confirmation(name, remark="符方通过")
        frappe.set_user(TEST_USERS["研发项目"])
        submit_sample_confirmation(name, remark="样板通过")
        self.assertEqual(set(active()), {"material_release", "bom_draft"})
        self.assertEqual(active()["bom_draft"], revision)
        frappe.set_user(TEST_USERS["工程文员"])
        approve_material_release(name, note="放行通过")
        self.assertEqual(active(), {"bom_draft": revision})

    def test_legacy_pending_pr_timer_migration(self) -> None:
        from epower_erp.controllers.reminders import backfill_active_timers

        so = self._create_and_submit_two_line_so()
        names = [r["name"] for r in list_so_line_trackers(sales_order=so.name)]
        entered = datetime(2026, 12, 10, 10)
        for name in names:
            frappe.db.set_value(
                "SO Line Tracker",
                name,
                {
                    "current_stage": STAGE_PENDING_PR,
                    "stage_entered_at": entered,
                },
            )
            frappe.db.set_value("SO Reminder Timer", {"so_line_tracker": name}, "is_active", 0)
        frappe.set_user("Administrator")
        filters = {"so_line_tracker": ["in", names], "is_active": 1}
        backfill_active_timers()
        timers = frappe.get_all(
            "SO Reminder Timer", filters=filters, fields=["name", "node_key", "entered_at"]
        )
        self.assertEqual(len(timers), 2)
        for timer in timers:
            self.assertEqual(timer.node_key, "pr_generation")
            self.assertEqual(timer.entered_at, entered)
        backfill_active_timers()
        self.assertCountEqual(
            frappe.get_all("SO Reminder Timer", filters=filters, pluck="name"),
            [t.name for t in timers],
        )

    def test_confirmed_bom_to_pricing_replays_once(self) -> None:
        from uuid import uuid4

        from epower_erp.api.ai_confirmation import confirm_draft

        frappe.set_user("Administrator")
        code = self._ensure_item("TEST-QUOTE-" + frappe.generate_hash(length=6), "报价回放")
        so = self._create_and_submit_two_line_so()
        tracker = list_so_line_trackers(sales_order=so.name)[0]["name"]
        target = {"tracker_name": tracker, "finished_item_code": self.fg_item_1}
        bom_input = {**target, "items": [{"item_code": code, "qty": 2}]}
        frappe.set_user(TEST_USERS["结构工程师"])
        key = str(uuid4())
        bom = confirm_draft(key, "bom", bom_input)
        self.assertEqual(confirm_draft(key, "bom", bom_input), bom)
        submit_bom_for_review(bom["bom_name"], revision_note="初版送审")
        frappe.set_user(TEST_USERS["研发工程"])
        submit_spec_confirmation(tracker, remark="符方通过")
        frappe.set_user(TEST_USERS["研发项目"])
        submit_sample_confirmation(tracker, remark="样板通过")
        frappe.set_user(TEST_USERS["工程文员"])
        approve_material_release(tracker, note="放行")
        frappe.set_user(TEST_USERS["研发主管"])
        approve_bom(bom["bom_name"])
        frappe.set_user(TEST_USERS["计划员"])
        mr = generate_pr_for_tracker(tracker)["material_request"]
        frappe.set_user(TEST_USERS["开发采购"])
        line = get_pr_pricing_workbench(tracker)["items"][0]
        pricing = {
            **target,
            "material_request": mr,
            "items": [
                {
                    "item_code": code,
                    "material_request_item": line["material_request_item"],
                    "supplier": self.supplier,
                    "currency": self.currency,
                    "unit_price": 10,
                }
            ],
        }
        with self.assertRaises(frappe.ValidationError):
            confirm_draft(str(uuid4()), "pricing", {**pricing, "material_request": "WRONG"})
        key = str(uuid4())
        result = confirm_draft(key, "pricing", pricing)
        self.assertTrue(result["is_ready"])
        history = get_so_line_tracker_detail(tracker)["history"]
        self.assertEqual(confirm_draft(key, "pricing", pricing), result)
        self.assertEqual(get_so_line_tracker_detail(tracker)["history"], history)


class TestReminderConcurrency(FrappeTestCase):
    def test_competing_scans_skip_locked_timers(self) -> None:
        from concurrent.futures import ThreadPoolExecutor

        site = frappe.local.site
        marker = "scan-" + frappe.generate_hash(length=10)

        def fixture(create: bool) -> None:
            frappe.init(site=site)
            try:
                frappe.connect()
                if create:
                    frappe.db.sql(
                        "INSERT INTO `tabSO Reminder Timer` "
                        "(name, is_active, entered_at, next_remind_at, so_line_tracker) "
                        "VALUES (%s, 1, NOW(), NOW(), %s)",
                        (marker, marker),
                    )
                else:
                    frappe.db.delete("SO Reminder Timer", {"name": marker})
                frappe.db.commit()
            finally:
                frappe.destroy()

        # A second connection scans while the first owns the due rows.
        def competing_scan() -> int:
            frappe.init(site=site)
            try:
                frappe.connect()
                frappe.db.sql("SET SESSION innodb_lock_wait_timeout=2")
                return int(
                    scan_and_dispatch_due_reminders(now=datetime(2035, 1, 1, 12), channels={})[
                        "scanned"
                    ]
                )
            finally:
                frappe.db.rollback()
                frappe.destroy()

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(fixture, True).result()
            try:
                # The first scanner holds its transaction open through dispatch.
                rows = frappe.db.sql(
                    "SELECT name FROM `tabSO Reminder Timer` WHERE is_active=1 FOR UPDATE"
                )
                self.assertIn((marker,), rows)
                self.assertEqual(pool.submit(competing_scan).result(timeout=15), 0)
            finally:
                frappe.db.rollback()
                pool.submit(fixture, False).result()


class TestAIWriteReceipt(FrappeTestCase):
    def test_atomic_sales_order_replay_after_lost_response(self) -> None:
        from uuid import uuid4

        from epower_erp.api.ai_confirmation import confirm_draft

        data = TestSOLineTrackerIntegration
        data._ensure_master_data()
        key = str(uuid4())
        payload = {
            "customer": data.customer,
            "company": data.company,
            "delivery_date": add_days(nowdate(), 10),
            "submit": True,
            "items": [
                {"item_code": data.fg_item_1, "qty": 2, "rate": 100, "warehouse": data.warehouse}
            ],
        }
        before = frappe.db.count("Sales Order")
        first = confirm_draft(key, "so", payload)
        second = confirm_draft(key, "so", payload)
        self.assertEqual(first, second)
        self.assertEqual(first["docstatus"], 1)
        self.assertEqual(len(first["trackers"]), 1)
        self.assertEqual(frappe.db.count("Sales Order"), before + 1)
        with self.assertRaises(frappe.ValidationError):
            confirm_draft(key, "so", {**payload, "submit": False})
