from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from epower_erp.rules.rbac import SENSITIVE_PAYLOAD_KEYS

E2E_ENABLED = os.environ.get("EPOWER_E2E_TEST", "") == "1"

pytestmark = pytest.mark.skipif(
    not E2E_ENABLED,
    reason="Set EPOWER_E2E_TEST=1 with live Docker Compose stack & demo seed to run full E2E.",
)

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

ROLE_ACCOUNTS: dict[str, str] = {
    "销售跟单": "sales@epower.local",
    "研发工程": "rd.spec@epower.local",
    "研发项目": "rd.sample@epower.local",
    "工程文员": "doc.clerk@epower.local",
    "结构工程师": "struct.eng@epower.local",
    "研发主管": "rd.lead@epower.local",
    "计划员": "planner@epower.local",
    "开发采购": "sourcing@epower.local",
    "执行采购": "buyer@epower.local",
}


def _load_dotenv_into_os() -> None:
    env_file = Path(__file__).resolve().parents[2] / ".env"
    if not env_file.is_file():
        return
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def _assert_no_sensitive_keys(payload: Any) -> None:
    if isinstance(payload, dict):
        for k, v in payload.items():
            assert k not in SENSITIVE_PAYLOAD_KEYS, f"Leaked sensitive key {k!r} to non-purchasing"
            _assert_no_sensitive_keys(v)
    elif isinstance(payload, list):
        for item in payload:
            _assert_no_sensitive_keys(item)


class _FrappeSessionClient:
    def __init__(self, base_url: str, site_name: str, usr: str, pwd: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.site_name = site_name
        self.client = httpx.Client(
            timeout=30.0,
            headers={"Host": site_name, "Accept": "application/json"},
        )
        resp = self.client.post(
            f"{self.base_url}/api/method/login",
            json={"usr": usr, "pwd": pwd},
        )
        assert resp.status_code == 200, f"Login failed for {usr}: {resp.text}"

    def close(self) -> None:
        self.client.close()

    def call_method(
        self,
        method: str,
        *,
        http_method: str = "POST",
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        expect_ok: bool = True,
    ) -> httpx.Response:
        url = f"{self.base_url}/api/method/{method}"
        resp = self.client.request(http_method, url, params=params, json=json_body)
        if expect_ok:
            assert resp.status_code == 200, f"{method} failed ({resp.status_code}): {resp.text}"
        return resp

    def resource_post(self, doctype: str, body: dict[str, Any]) -> dict[str, Any]:
        resp = self.client.post(f"{self.base_url}/api/resource/{doctype}", json=body)
        assert resp.status_code in (200, 201), f"POST {doctype} failed: {resp.text}"
        return dict(resp.json()["data"])

    def resource_put(self, doctype: str, name: str, body: dict[str, Any]) -> dict[str, Any]:
        resp = self.client.put(f"{self.base_url}/api/resource/{doctype}/{name}", json=body)
        assert resp.status_code == 200, f"PUT {doctype}/{name} failed: {resp.text}"
        return dict(resp.json()["data"])

    def resource_get_list(
        self,
        doctype: str,
        *,
        fields: list[str] | None = None,
        filters: list[list[Any]] | None = None,
    ) -> httpx.Response:
        params: dict[str, Any] = {"limit_page_length": 50}
        if fields:
            params["fields"] = json.dumps(fields)
        if filters:
            params["filters"] = json.dumps(filters)
        return self.client.get(f"{self.base_url}/api/resource/{doctype}", params=params)


def test_full_stack_so_to_po_reminders_rbac_and_ai_tracking_e2e() -> None:
    _load_dotenv_into_os()
    erp_url = os.environ.get("E2E_ERPNEXT_URL", "http://127.0.0.1:8080").rstrip("/")
    ai_url = os.environ.get("E2E_AI_URL", "http://127.0.0.1:8100").rstrip("/")
    cockpit_url = os.environ.get("E2E_COCKPIT_URL", "http://127.0.0.1:3000").rstrip("/")
    site_name = os.environ.get("ERPNEXT_SITE_NAME", "erp.localhost")
    admin_pwd = os.environ.get("ERPNEXT_ADMIN_PASSWORD", "change-me-admin")
    demo_pwd = os.environ.get("DEMO_USER_PASSWORD", "EpowerDemo!2026")

    # 1. Verify all 3 services healthy + Cockpit UI + 6 read-only tools via Cockpit proxy
    with httpx.Client(timeout=20.0) as http:
        assert (
            http.get(f"{erp_url}/api/method/ping", headers={"Host": site_name}).status_code == 200
        )
        assert http.get(f"{ai_url}/health").status_code == 200
        cockpit_health = http.get(f"{cockpit_url}/api/health")
        assert cockpit_health.status_code == 200
        cockpit_home = http.get(f"{cockpit_url}/")
        assert cockpit_home.status_code == 200
        assert "智能跟单" in cockpit_home.text or "ERP" in cockpit_home.text

        tools_resp = http.get(f"{cockpit_url}/api/ai/api/v1/tracking/tools")
        assert tools_resp.status_code == 200
        tools = tools_resp.json()
        assert len(tools) == 6
        assert all(t["read_only"] is True for t in tools)

        kb_resp = http.get(f"{cockpit_url}/api/ai/api/v1/knowledge/documents")
        assert kb_resp.status_code == 200
        assert kb_resp.json()["total"] >= 4

    # 2. Login as Administrator and all 9 RBAC roles
    admin = _FrappeSessionClient(erp_url, site_name, "Administrator", admin_pwd)
    sessions: dict[str, _FrappeSessionClient] = {
        role: _FrappeSessionClient(erp_url, site_name, email, demo_pwd)
        for role, email in ROLE_ACCOUNTS.items()
    }

    cleanup_sos: list[str] = []
    cleanup_pos: list[str] = []
    cleanup_mrs: list[str] = []
    cleanup_boms: list[str] = []

    try:
        # 3. Verify 5 seeded demo SOs exist
        seeded_sos_resp = admin.resource_get_list(
            "Sales Order",
            fields=["name", "po_no", "docstatus"],
            filters=[
                ["Sales Order", "po_no", "like", "DEMO-SEED-%"],
                ["Sales Order", "docstatus", "=", 1],
            ],
        )
        assert seeded_sos_resp.status_code == 200
        seeded_sos = seeded_sos_resp.json()["data"]
        assert {row["po_no"] for row in seeded_sos} == {
            "DEMO-SEED-01",
            "DEMO-SEED-02",
            "DEMO-SEED-03",
            "DEMO-SEED-04",
            "DEMO-SEED-05",
        }

        all_trackers = admin.call_method(
            "epower_erp.api.tracker.list_so_line_trackers", http_method="GET"
        ).json()["message"]
        demo02_so = next(r["name"] for r in seeded_sos if r["po_no"] == "DEMO-SEED-02")
        demo03_so = next(r["name"] for r in seeded_sos if r["po_no"] == "DEMO-SEED-03")
        demo05_so = next(r["name"] for r in seeded_sos if r["po_no"] == "DEMO-SEED-05")

        demo02_tracker = next(t for t in all_trackers if t["sales_order"] == demo02_so)
        demo03_tracker = next(t for t in all_trackers if t["sales_order"] == demo03_so)
        demo05_tracker = next(t for t in all_trackers if t["sales_order"] == demo05_so)

        # 4. Manual SO creation (销售跟单) -> auto-creates tracker & independent reminder timer
        delivery_date = (date.today() + timedelta(days=14)).isoformat()
        manual_so = sessions["销售跟单"].resource_post(
            "Sales Order",
            {
                "customer": "华东精密机械有限公司",
                "delivery_date": delivery_date,
                "items": [
                    {
                        "item_code": "FG-BRKT-03",
                        "qty": 100,
                        "rate": 140,
                        "delivery_date": delivery_date,
                    }
                ],
            },
        )
        manual_so_name = manual_so["name"]
        cleanup_sos.append(manual_so_name)
        sessions["销售跟单"].resource_put("Sales Order", manual_so_name, {"docstatus": 1})

        manual_trackers = (
            sessions["销售跟单"]
            .call_method(
                "epower_erp.api.tracker.list_so_line_trackers",
                http_method="GET",
                params={"sales_order": manual_so_name},
            )
            .json()["message"]
        )
        assert len(manual_trackers) == 1
        tracker_name = manual_trackers[0]["name"]
        assert manual_trackers[0]["current_stage"] == "并行研发确认"

        # 5. AI Conversion SO Draft + Human Confirm via Cockpit proxy
        with httpx.Client(timeout=30.0) as http:
            so_draft_resp = http.post(
                f"{cockpit_url}/api/ai/api/v1/conversions/so/draft",
                data={
                    "raw_text": (
                        f"客户 华南智能家居科技有限公司 急单订购 FG-LOCK-01 20件，"
                        f"交期 {delivery_date}，单价 165。"
                    ),
                    "provider_mode": "default",
                    "allow_fallback": "true",
                },
            )
            assert so_draft_resp.status_code == 200
            so_draft = so_draft_resp.json()["draft"]
            assert so_draft_resp.json()["meta"]["requires_human_confirmation"] is True

            # Verify draft did NOT create SO in ERP before human confirmation
            pre_count = len(
                admin.call_method(
                    "epower_erp.api.tracker.list_so_line_trackers",
                    http_method="GET",
                    params={"customer": "华南智能家居科技有限公司"},
                ).json()["message"]
            )

            so_confirm_resp = http.post(
                f"{cockpit_url}/api/ai/api/v1/conversions/so/confirm",
                json={
                    "draft_id": so_draft["draft_id"],
                    "customer": "华南智能家居科技有限公司",
                    "delivery_date": delivery_date,
                    "items": [{"item_code": "FG-LOCK-01", "qty": 20, "rate": 165}],
                    "submit": True,
                },
            )
            assert so_confirm_resp.status_code == 200, so_confirm_resp.text
            ai_so_name = so_confirm_resp.json()["sales_order"]
            cleanup_sos.append(ai_so_name)

            post_count = len(
                admin.call_method(
                    "epower_erp.api.tracker.list_so_line_trackers",
                    http_method="GET",
                    params={"customer": "华南智能家居科技有限公司"},
                ).json()["message"]
            )
            assert post_count == pre_count + 1

        # 6. Parallel 符方 & 样板确认 -> 物料放行退回 -> 重新确认 -> 物料放行通过
        sessions["研发工程"].call_method(
            "epower_erp.api.rd_workflow.submit_spec_confirmation",
            json_body={
                "tracker_name": tracker_name,
                "remark": "E2E 初次符方确认",
                "attachment_filename": "spec.pdf",
                "attachment_content_base64": SAMPLE_PDF_B64,
            },
        )
        sessions["研发项目"].call_method(
            "epower_erp.api.rd_workflow.submit_sample_confirmation",
            json_body={
                "tracker_name": tracker_name,
                "remark": "E2E 初次样板确认",
                "attachment_filename": "sample.png",
                "attachment_content_base64": SAMPLE_PNG_B64,
            },
        )
        # 物料放行退回
        return_res = (
            sessions["工程文员"]
            .call_method(
                "epower_erp.api.rd_workflow.return_material_release",
                json_body={
                    "tracker_name": tracker_name,
                    "reason": "E2E 验证退回重确认",
                    "target": "both",
                },
            )
            .json()["message"]
        )
        assert return_res["current_stage"] == "并行研发确认"

        # Re-confirm & approve release
        sessions["研发工程"].call_method(
            "epower_erp.api.rd_workflow.submit_spec_confirmation",
            json_body={"tracker_name": tracker_name, "remark": "补强公差标注后符方通过"},
        )
        sessions["研发项目"].call_method(
            "epower_erp.api.rd_workflow.submit_sample_confirmation",
            json_body={"tracker_name": tracker_name, "remark": "样板复验合格"},
        )
        release_res = (
            sessions["工程文员"]
            .call_method(
                "epower_erp.api.rd_workflow.approve_material_release",
                json_body={"tracker_name": tracker_name, "note": "双确认齐全予以放行"},
            )
            .json()["message"]
        )
        assert release_res["current_stage"] == "待BOM起草与审核"

        # 7. BOM Hard Gate (DEMO-SEED-02 pre-release draft BOM must reject) + reject/revise/approve
        pre_release_bom = demo02_tracker["linked_documents"]["bom"]
        assert pre_release_bom
        gate_resp = sessions["研发主管"].call_method(
            "epower_erp.api.bom_review.approve_bom",
            json_body={"bom_name": pre_release_bom},
            expect_ok=False,
        )
        assert gate_resp.status_code >= 400

        # Test AI BOM conversion endpoint with RAG citations via Cockpit proxy
        with httpx.Client(timeout=30.0) as http:
            bom_ai_resp = http.post(
                f"{cockpit_url}/api/ai/api/v1/conversions/bom/draft",
                json={
                    "tracker_name": tracker_name,
                    "process_description": (
                        "高抗振防松安装支架 FG-BRKT-03，需 304不锈钢板与 M4螺丝防松螺母"
                    ),
                    "top_k": 3,
                    "provider_mode": "default",
                    "allow_fallback": True,
                },
            )
            assert bom_ai_resp.status_code == 200
            assert bom_ai_resp.json()["rag_citations"]

        # Create v1 BOM missing RM-NUT-M4, check no-self-approval, submit, reject, revise, approve
        v1 = (
            sessions["结构工程师"]
            .call_method(
                "epower_erp.api.bom_review.create_bom_draft_for_tracker",
                json_body={
                    "tracker_name": tracker_name,
                    "items": [
                        {"item_code": "RM-STEEL-304", "qty": 1.5, "uom": "Kg"},
                        {"item_code": "RM-SCREW-M4", "qty": 4.0, "uom": "Nos"},
                    ],
                },
            )
            .json()["message"]
        )
        cleanup_boms.append(v1["bom_name"])

        self_approve_resp = sessions["结构工程师"].call_method(
            "epower_erp.api.bom_review.approve_bom",
            json_body={"bom_name": v1["bom_name"]},
            expect_ok=False,
        )
        assert self_approve_resp.status_code == 403

        sessions["结构工程师"].call_method(
            "epower_erp.api.bom_review.submit_bom_for_review",
            json_body={"bom_name": v1["bom_name"], "revision_note": "E2E初版提交"},
        )
        rej = (
            sessions["研发主管"]
            .call_method(
                "epower_erp.api.bom_review.reject_bom",
                json_body={"bom_name": v1["bom_name"], "reject_reason": "漏配 RM-NUT-M4 防松螺母"},
            )
            .json()["message"]
        )
        v2_bom = rej["next_draft_bom"]
        cleanup_boms.append(v2_bom)

        # Edit v2 to add RM-NUT-M4
        v2_doc = admin.client.get(f"{erp_url}/api/resource/BOM/{v2_bom}").json()["data"]
        v2_items = v2_doc["items"] + [{"item_code": "RM-NUT-M4", "qty": 4.0, "uom": "Nos"}]
        sessions["结构工程师"].resource_put("BOM", v2_bom, {"items": v2_items})

        sessions["结构工程师"].call_method(
            "epower_erp.api.bom_review.submit_bom_for_review",
            json_body={"bom_name": v2_bom, "revision_note": "补齐 RM-NUT-M4 防松螺母"},
        )
        diff = (
            sessions["研发主管"]
            .call_method(
                "epower_erp.api.bom_review.get_bom_version_diff",
                http_method="GET",
                params={"bom_name": v2_bom},
            )
            .json()["message"]
        )
        assert any(a["item_code"] == "RM-NUT-M4" for a in diff["added"])

        approved = (
            sessions["研发主管"]
            .call_method(
                "epower_erp.api.bom_review.approve_bom",
                json_body={"bom_name": v2_bom},
            )
            .json()["message"]
        )
        assert approved["docstatus"] == 1

        # 8. Net-shortage PR generation (计划员)
        pr_res = (
            sessions["计划员"]
            .call_method(
                "epower_erp.api.procurement.generate_pr_for_tracker",
                json_body={"tracker_name": tracker_name, "required_date": delivery_date},
            )
            .json()["message"]
        )
        mr_name = pr_res["material_request"]
        assert mr_name
        cleanup_mrs.append(mr_name)

        # 9. Missing price hard gate + multi-supplier pricing (开发采购)
        blocked_po_resp = sessions["执行采购"].call_method(
            "epower_erp.api.procurement.convert_pr_to_purchase_orders",
            json_body={"tracker_name": tracker_name},
            expect_ok=False,
        )
        assert blocked_po_resp.status_code >= 400

        wb = (
            sessions["开发采购"]
            .call_method(
                "epower_erp.api.procurement.get_pr_pricing_workbench",
                http_method="GET",
                params={"tracker_name": tracker_name},
            )
            .json()["message"]
        )
        wb_items = wb["items"]
        assert len(wb_items) >= 2

        supplier_by_code = {
            "RM-STEEL-304": ("华南金属材料供应商", 25.5),
            "RM-SCREW-M4": ("华东标准紧固件供应商", 0.52),
            "RM-NUT-M4": ("华东标准紧固件供应商", 0.42),
        }
        pricing_entries = [
            {
                "material_request_item": row["material_request_item"],
                "item_code": row["item_code"],
                "supplier": supplier_by_code.get(row["item_code"], ("华南金属材料供应商", 20.0))[0],
                "unit_price": supplier_by_code.get(row["item_code"], ("华南金属材料供应商", 20.0))[
                    1
                ],
                "currency": "CNY",
            }
            for row in wb_items
        ]
        price_res = (
            sessions["开发采购"]
            .call_method(
                "epower_erp.api.procurement.record_pr_item_pricing",
                json_body={"tracker_name": tracker_name, "items": pricing_entries},
            )
            .json()["message"]
        )
        assert price_res["is_ready"] is True

        # 10. Supplier-split PO creation & formal submit (执行采购)
        po_split = (
            sessions["执行采购"]
            .call_method(
                "epower_erp.api.procurement.convert_pr_to_purchase_orders",
                json_body={"tracker_name": tracker_name},
            )
            .json()["message"]
        )
        created_pos = po_split["purchase_orders"]
        assert len(created_pos) == 2
        po_names = [po["name"] for po in created_pos]
        cleanup_pos.extend(po_names)

        submit_res = (
            sessions["执行采购"]
            .call_method(
                "epower_erp.api.procurement.submit_purchase_orders",
                json_body={"po_names": po_names},
            )
            .json()["message"]
        )
        assert all(p["docstatus"] == 1 for p in submit_res["submitted_purchase_orders"])

        final_detail = (
            sessions["执行采购"]
            .call_method(
                "epower_erp.api.tracker.get_so_line_tracker_detail",
                http_method="GET",
                params={"tracker_name": tracker_name},
            )
            .json()["message"]
        )
        assert final_detail["current_stage"] == "采购完成"

        # 11. Per-SO-line independent reminder trigger & audit log
        admin.call_method("epower_erp.api.reminders.trigger_reminder_scan_now", json_body={})
        rem_status = admin.call_method(
            "epower_erp.api.reminders.get_reminder_status_for_tracker",
            http_method="GET",
            params={"tracker_name": demo05_tracker["name"]},
        ).json()["message"]
        assert rem_status["timers"]
        assert rem_status["logs"]

        # 12. Non-purchasing RBAC price masking
        for non_purchasing_role in ("销售跟单", "研发工程"):
            sess = sessions[non_purchasing_role]
            po_list = sess.resource_get_list("Purchase Order")
            if po_list.status_code == 200:
                assert po_list.json()["data"] == []
            else:
                assert po_list.status_code == 403

            wb_denied = sess.call_method(
                "epower_erp.api.procurement.get_pr_pricing_workbench",
                http_method="GET",
                params={"tracker_name": tracker_name},
                expect_ok=False,
            )
            assert wb_denied.status_code == 403

            proc_detail = sess.call_method(
                "epower_erp.api.procurement.get_procurement_detail",
                http_method="GET",
                params={"tracker_name": tracker_name},
            ).json()["message"]
            _assert_no_sensitive_keys(proc_detail)

        # 13. Live AI multi-tool tracking query & single-order diagnosis through Cockpit proxy
        with httpx.Client(timeout=45.0) as http:
            q_resp = http.post(
                f"{cockpit_url}/api/ai/api/v1/tracking/query",
                json={"question": "明天需料最紧急的订单是什么？当前卡在哪里？"},
            )
            assert q_resp.status_code == 200, q_resp.text
            q_body = q_resp.json()
            assert q_body["erp_facts"]
            assert q_body["meta"]["privacy_scrubbed"] is True
            if q_body["reminder_drafts"]:
                assert q_body["reminder_drafts"][0]["auto_send_allowed"] is False

            d_resp = http.post(
                f"{cockpit_url}/api/ai/api/v1/tracking/diagnose/{demo03_tracker['name']}",
                json={
                    "question": (
                        "请深度诊断这笔订单为什么卡在 BOM 阶段，"
                        "并结合工程知识库给出建议和催办文案。"
                    )
                },
            )
            assert d_resp.status_code == 200, d_resp.text
            d_body = d_resp.json()
            assert d_body["focus_tracker"] == demo03_tracker["name"]
            assert d_body["erp_facts"][0]["fact_verified"] is True
            assert d_body["ai_analysis"]["rag_citations"]
            assert d_body["reminder_drafts"]
            assert d_body["reminder_drafts"][0]["auto_send_allowed"] is False

    finally:
        # Best-effort cleanup of E2E temporary records while keeping the 5 seeded demo SOs intact
        for po_name in cleanup_pos:
            admin.client.put(
                f"{erp_url}/api/resource/Purchase Order/{po_name}",
                json={"docstatus": 2},
            )
        for mr_name in cleanup_mrs:
            admin.client.put(
                f"{erp_url}/api/resource/Material Request/{mr_name}",
                json={"docstatus": 2},
            )
        for bom_name in reversed(cleanup_boms):
            admin.client.put(f"{erp_url}/api/resource/BOM/{bom_name}", json={"docstatus": 2})
        for so_name in cleanup_sos:
            admin.client.put(f"{erp_url}/api/resource/Sales Order/{so_name}", json={"docstatus": 2})

        admin.close()
        for sess in sessions.values():
            sess.close()
