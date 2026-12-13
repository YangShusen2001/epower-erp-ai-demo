from __future__ import annotations

from typing import Any

import frappe
from epower_erp.api.bom_review import (
    approve_bom,
    create_bom_draft_for_tracker,
    get_bom_version_diff,
    reject_bom,
    submit_bom_for_review,
)
from epower_erp.api.rd_workflow import (
    approve_material_release,
    return_material_release,
    submit_sample_confirmation,
    submit_spec_confirmation,
    upload_tracker_attachment,
)
from epower_erp.api.tracker import get_so_line_tracker_detail, list_so_line_trackers
from epower_erp.epower_erp.report.so_line_tracking_overview.so_line_tracking_overview import (
    execute as execute_tracking_report,
)
from epower_erp.rules.bom_review import BOM_APPROVED, BOM_REJECTED
from epower_erp.rules.rbac import BUSINESS_ROLES, PURCHASING_ROLES
from epower_erp.rules.rd_workflow import RELEASE_APPROVED, RELEASE_RETURNED
from epower_erp.rules.so_tracking import (
    CONFIRM_APPROVED,
    CONFIRM_PENDING,
    STAGE_CANCELLED,
    STAGE_PARALLEL_RD,
    STAGE_PENDING_BOM,
    STAGE_PENDING_PR,
    STAGE_PENDING_RELEASE,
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

        # Line 2: only 符方 passes -> 工程文员 cannot release yet
        frappe.set_user(TEST_USERS["研发工程"])
        submit_spec_confirmation(t2, remark="L2符方通过")
        frappe.set_user(TEST_USERS["工程文员"])
        with self.assertRaises(frappe.ValidationError):
            approve_material_release(t2, note="未打样尝试放行")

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
        t1 = list_so_line_trackers(sales_order=so.name)[0]["name"]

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

        # Hard gate 1: 研发主管 CANNOT approve BOM before 符方 + 样板确认 + 物料放行
        frappe.set_user(TEST_USERS["研发主管"])
        with self.assertRaises(frappe.ValidationError):
            approve_bom(bom_v1)

        # Hard gate 2: self-approval forbidden even after release
        frappe.set_user(dual_email)
        dual_bom = create_bom_draft_for_tracker(
            t1,
            items=[{"item_code": self.rm_steel, "qty": 2.0}],
        )["bom_name"]

        # Complete parallel confirmations + material release
        frappe.set_user(TEST_USERS["研发工程"])
        submit_spec_confirmation(t1, remark="符方通过")
        frappe.set_user(TEST_USERS["研发项目"])
        submit_sample_confirmation(t1, remark="样板通过")
        frappe.set_user(TEST_USERS["工程文员"])
        approve_material_release(t1, note="物料放行通过")

        frappe.set_user(dual_email)
        with self.assertRaises(frappe.PermissionError):
            approve_bom(dual_bom)

        # 结构工程师 submits BOM v1 for review
        frappe.set_user(TEST_USERS["结构工程师"])
        submit_bom_for_review(bom_v1, revision_note="初版结构拆解")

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
