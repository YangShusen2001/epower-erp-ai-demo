from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
from ai_service.app import create_app
from ai_service.config import AISettings
from ai_service.fakes import FakeLLMProvider, InMemoryERPAdapter
from ai_service.interfaces.erp import ERPNextAdapter, SOConfirmInput, SOConfirmLineInput
from ai_service.interfaces.knowledge import SQLiteHybridKnowledgeRetriever
from ai_service.interfaces.llm import LLMProviderRouter, LLMTimeoutError
from ai_service.services.audit import AuditLogger
from fastapi.testclient import TestClient
from openpyxl import Workbook


def _build_test_client(
    tmp_path: Path,
    *,
    primary_llm: FakeLLMProvider | None = None,
    ollama_llm: FakeLLMProvider | None = None,
    erp: InMemoryERPAdapter | None = None,
) -> tuple[TestClient, FakeLLMProvider, FakeLLMProvider, InMemoryERPAdapter, Path]:
    primary = primary_llm or FakeLLMProvider(provider_name="deepseek", model_name="deepseek-chat")
    ollama = ollama_llm or FakeLLMProvider(
        provider_name="ollama", model_name="qwen2.5:7b", is_local=True
    )
    adapter = erp or InMemoryERPAdapter()
    rag = SQLiteHybridKnowledgeRetriever(persist_dir=tmp_path / "rag")
    audit_path = tmp_path / "audit" / "metrics.jsonl"
    audit = AuditLogger(log_path=audit_path)
    app = create_app(
        settings=AISettings(rag_persist_dir=str(tmp_path / "rag")),
        llm_router=LLMProviderRouter(primary=primary, ollama=ollama),
        erp_adapter=adapter,
        knowledge_retriever=rag,
        audit_logger=audit,
    )
    return TestClient(app), primary, ollama, adapter, audit_path


def test_so_conversion_draft_schema_gate_fallback_and_confirm(tmp_path: Path) -> None:
    client, primary, ollama, erp, audit_path = _build_test_client(tmp_path)

    primary.push(
        json.dumps(
            {
                "customer": "华东精密客户",
                "delivery_date": "2026-12-30",
                "remarks": "邮件来单",
                "items": [
                    {"item_code": "FG-LOCK-01", "qty": 50, "uom": "Nos"},
                ],
                "missing_fields": [],
            }
        )
    )

    resp = client.post(
        "/api/v1/conversions/so/draft",
        data={
            "raw_text": "SECRET_CLIENT_EMAIL 华东精密客户 订购 FG-LOCK-01 50件 2026-12-30交货",
            "provider_mode": "default",
            "allow_fallback": "true",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"]["requires_human_confirmation"] is True
    assert body["meta"]["privacy_notice"]["supports_ollama_switch"] is True
    assert "隐私提示" in body["meta"]["privacy_notice"]["message"]
    assert body["draft"]["customer"] == "华东精密客户"
    assert body["draft"]["customer_matched_in_erp"] is True
    assert body["draft"]["items"][0]["matched_in_erp"] is True
    # Draft must NEVER write to ERPNext automatically
    assert len(erp.created_sales_orders) == 0

    # Invalid LLM schema (qty <= 0) must be blocked with 422 when allow_fallback=false
    primary.push(
        json.dumps(
            {
                "customer": "华东精密客户",
                "delivery_date": "2026-12-30",
                "items": [{"item_code": "FG-LOCK-01", "qty": -5}],
            }
        )
    )
    bad_resp = client.post(
        "/api/v1/conversions/so/draft",
        data={"raw_text": "test", "allow_fallback": "false"},
    )
    assert bad_resp.status_code == 422
    assert len(erp.created_sales_orders) == 0

    # Local Ollama + Excel upload + deterministic fallback on timeout
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["customer", "item_code", "qty", "delivery_date"])
    ws.append(["华东精密客户", "FG-HINGE-02", 80, "2026-12-29"])
    buf = io.BytesIO()
    wb.save(buf)

    ollama.push(LLMTimeoutError("ollama timeout"))
    xlsx_resp = client.post(
        "/api/v1/conversions/so/draft",
        data={"provider_mode": "ollama", "allow_fallback": "true"},
        files={
            "file": (
                "so_demand.xlsx",
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert xlsx_resp.status_code == 200
    xlsx_body = xlsx_resp.json()
    assert xlsx_body["meta"]["is_local"] is True
    assert xlsx_body["meta"]["fallback_used"] is True
    assert xlsx_body["draft"]["items"][0]["item_code"] == "FG-HINGE-02"
    assert xlsx_body["draft"]["items"][0]["qty"] == 80.0

    # Explicit human confirmation writes to ERPNext
    confirm_resp = client.post(
        "/api/v1/conversions/so/confirm",
        json={
            "draft_id": body["draft"]["draft_id"],
            "customer": "华东精密客户",
            "delivery_date": "2026-12-30",
            "submit": True,
            "items": [{"item_code": "FG-LOCK-01", "qty": 50}],
        },
    )
    assert confirm_resp.status_code == 200
    confirm_data = confirm_resp.json()
    assert confirm_data["confirmed"] is True
    assert len(confirm_data["trackers"]) == 1
    assert len(erp.created_sales_orders) == 1

    # Sanitized audit log check: never persists raw input prompt or email markers
    audit_text = audit_path.read_text(encoding="utf-8")
    assert "SECRET_CLIENT_EMAIL" not in audit_text
    assert "/api/v1/conversions/so/draft" in audit_text


def test_bom_conversion_with_rag_citations_and_erp_gate(tmp_path: Path) -> None:
    client, primary, _ollama, erp, _audit_path = _build_test_client(tmp_path)

    # 1. Import engineering knowledge documents via upload and JSON endpoints
    up_resp = client.post(
        "/api/v1/knowledge/documents/upload",
        data={
            "title": "门锁外壳 304 材质与紧固规范",
            "category": "工程SOP",
            "tags": "门锁,304,M4螺丝",
            "raw_text": (
                "精密门锁外壳 FG-LOCK-01 需配置 RM-STEEL-304（单耗 1.2 Kg）及 "
                "RM-SCREW-M4（单耗 4 Nos）。"
            ),
        },
    )
    assert up_resp.status_code == 200
    doc_id = up_resp.json()["doc_id"]

    search_resp = client.post(
        "/api/v1/knowledge/search",
        json={"query": "门锁外壳 RM-STEEL-304", "top_k": 3},
    )
    assert search_resp.status_code == 200
    hits = search_resp.json()["hits"]
    assert hits
    real_source_id = hits[0]["source_id"]

    # 2. LLM references both a real RAG source_id and a fabricated one -> fabricated stripped
    primary.push(
        json.dumps(
            {
                "finished_item_code": "FG-LOCK-01",
                "items": [
                    {
                        "item_code": "RM-STEEL-304",
                        "qty": 1.2,
                        "uom": "Kg",
                        "source_citation": real_source_id,
                        "rationale": "依据工程SOP不锈钢板单耗",
                    },
                    {
                        "item_code": "RM-SCREW-M4",
                        "qty": 4,
                        "uom": "Nos",
                        "source_citation": "KB-FAKE-999",
                        "rationale": "防松紧固螺丝",
                    },
                ],
                "engineering_notes": "建议附防松装配说明",
                "missing_fields": [],
            }
        )
    )
    bom_draft_resp = client.post(
        "/api/v1/conversions/bom/draft",
        json={
            "tracker_name": "TRK-0001",
            "process_description": "精密门锁外壳 304 不锈钢板冲压，配 M4 防松螺丝",
            "allow_fallback": False,
        },
    )
    assert bom_draft_resp.status_code == 200
    bom_body = bom_draft_resp.json()
    assert bom_body["meta"]["requires_human_confirmation"] is True
    assert len(bom_body["rag_citations"]) >= 1
    assert bom_body["draft"]["items"][0]["source_citation"] == real_source_id
    assert bom_body["draft"]["items"][1]["source_citation"] == ""
    assert any("KB-FAKE-999" in w for w in bom_body["draft"]["warnings"])
    assert len(erp.created_boms) == 0

    # 3. Unauthorized role rejected by ERPAdapter
    denied_confirm = client.post(
        "/api/v1/conversions/bom/confirm",
        headers={"Authorization": "token sales-only"},
        json={
            "draft_id": bom_body["draft"]["draft_id"],
            "finished_item_code": "FG-LOCK-01",
            "tracker_name": "TRK-0001",
            "items": [{"item_code": "RM-STEEL-304", "qty": 1.2}],
        },
    )
    assert denied_confirm.status_code == 403

    # 4. Authorized confirmation creates draft BOM in ERPNext
    ok_confirm = client.post(
        "/api/v1/conversions/bom/confirm",
        json={
            "draft_id": bom_body["draft"]["draft_id"],
            "finished_item_code": "FG-LOCK-01",
            "tracker_name": "TRK-0001",
            "items": [
                {"item_code": "RM-STEEL-304", "qty": 1.2},
                {"item_code": "RM-SCREW-M4", "qty": 4},
            ],
        },
    )
    assert ok_confirm.status_code == 200
    assert ok_confirm.json()["confirmed"] is True
    assert len(erp.created_boms) == 1

    # Clean up knowledge doc check
    del_resp = client.delete(f"/api/v1/knowledge/documents/{doc_id}")
    assert del_resp.status_code == 200


def test_pricing_conversion_deviation_and_sanitized_audit(tmp_path: Path) -> None:
    client, primary, _ollama, erp, audit_path = _build_test_client(tmp_path)

    # RM-STEEL-304 historical latest price = 25.0 -> 32.5 is +30% (high deviation)
    # RM-SCREW-M4 historical latest price = 0.5 -> 0.52 is +4% (normal)
    primary.push(
        json.dumps(
            {
                "items": [
                    {
                        "item_code": "RM-STEEL-304",
                        "supplier": "华南金属供应商",
                        "unit_price": 32.5,
                        "currency": "CNY",
                    },
                    {
                        "item_code": "RM-SCREW-M4",
                        "supplier": "华东紧固件供应商",
                        "unit_price": 0.52,
                        "currency": "CNY",
                    },
                ],
                "missing_fields": [],
            }
        )
    )

    resp = client.post(
        "/api/v1/conversions/pricing/draft",
        data={
            "tracker_name": "TRK-0002",
            "raw_text": (
                "TOP_SECRET_QUOTE_TEXT 华南金属供应商报价 RM-STEEL-304 32.5元/Kg；"
                "华东紧固件供应商报价 RM-SCREW-M4 0.52元/Nos"
            ),
            "allow_fallback": "true",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"]["requires_human_confirmation"] is True
    assert body["draft"]["material_request"] == "MAT-MR-2026-0002"
    lines_by_code = {row["item_code"]: row for row in body["draft"]["items"]}
    assert lines_by_code["RM-STEEL-304"]["deviation_level"] == "high"
    assert lines_by_code["RM-STEEL-304"]["deviation_pct"] == 30.0
    assert lines_by_code["RM-SCREW-M4"]["deviation_level"] == "normal"
    assert len(erp.recorded_prices) == 0

    assert body["draft"]["target_currency"] == "CNY"
    # Confirm writes back to PR workbench
    confirm_resp = client.post(
        "/api/v1/conversions/pricing/confirm",
        json={
            "draft_id": body["draft"]["draft_id"],
            "tracker_name": "TRK-0002",
            "items": [
                {
                    "material_request_item": "MRI-001",
                    "item_code": "RM-STEEL-304",
                    "supplier": "华南金属供应商",
                    "unit_price": 32.5,
                    "currency": "CNY",
                },
                {
                    "material_request_item": "MRI-002",
                    "item_code": "RM-SCREW-M4",
                    "supplier": "华东紧固件供应商",
                    "unit_price": 0.52,
                    "currency": "CNY",
                },
            ],
        },
    )
    assert confirm_resp.status_code == 200
    confirm_data = confirm_resp.json()
    assert confirm_data["is_ready"] is True
    assert confirm_data["current_stage"] == "待执行采购"
    assert len(erp.recorded_prices) == 1
    assert erp.recorded_prices[0]["items"][0]["currency"] == "CNY"

    # Verify audit endpoint & disk log never store raw sensitive quote text or unit prices
    metrics_resp = client.get("/api/v1/audit/metrics")
    assert metrics_resp.status_code == 200
    assert len(metrics_resp.json()) >= 2
    audit_raw = audit_path.read_text(encoding="utf-8")
    assert "TOP_SECRET_QUOTE_TEXT" not in audit_raw
    assert "32.5" not in audit_raw


def test_pricing_xlsx_upload_fallback_and_confirm_schema_interception(tmp_path: Path) -> None:
    client, primary, _ollama, erp, _audit_path = _build_test_client(tmp_path)

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["item_code", "supplier", "unit_price", "currency"])
    ws.append(["RM-STEEL-304", "华南金属供应商", 28.0, "CNY"])
    buf = io.BytesIO()
    wb.save(buf)

    primary.push(LLMTimeoutError("timeout"))
    xlsx_resp = client.post(
        "/api/v1/conversions/pricing/draft",
        data={"tracker_name": "TRK-0002", "allow_fallback": "true"},
        files={
            "file": (
                "quote.xlsx",
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert xlsx_resp.status_code == 200
    body = xlsx_resp.json()
    assert body["meta"]["fallback_used"] is True
    assert body["draft"]["items"][0]["unit_price"] == 28.0
    assert body["draft"]["items"][0]["deviation_level"] == "warning"
    assert "RM-SCREW-M4" in body["draft"]["unmatched_pr_items"]

    # Confirm endpoints must enforce strict Pydantic validation (422) with zero writes
    bad_so = client.post(
        "/api/v1/conversions/so/confirm",
        json={
            "customer": "",
            "delivery_date": "2026-12-30",
            "items": [{"item_code": "FG-LOCK-01", "qty": 0}],
        },
    )
    assert bad_so.status_code == 422

    bad_bom = client.post(
        "/api/v1/conversions/bom/confirm",
        json={"tracker_name": "TRK-0001", "items": [{"item_code": "RM-STEEL-304", "qty": -1}]},
    )
    assert bad_bom.status_code == 422

    bad_price = client.post(
        "/api/v1/conversions/pricing/confirm",
        json={
            "tracker_name": "TRK-0002",
            "items": [
                {"item_code": "RM-STEEL-304", "supplier": "", "unit_price": 0},
            ],
        },
    )
    assert bad_price.status_code == 422

    assert len(erp.created_sales_orders) == 0
    assert len(erp.created_boms) == 0
    assert len(erp.recorded_prices) == 0


def test_real_erpnext_adapter_http_contract_and_error_decoding() -> None:
    seen_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(
            {
                "method": request.method,
                "path": request.url.path,
                "host": request.headers.get("Host"),
                "auth": request.headers.get("Authorization"),
            }
        )
        if request.url.path.endswith(".ai_confirmation.confirm_draft"):
            data = json.loads(request.content)
            assert data["kind"] == "so"
            assert data["draft_id"] == "00000000-0000-4000-8000-000000000001"
            assert json.loads(data["payload"])["items"][0]["warehouse"] == "Stores - EM"
            return httpx.Response(200, json={"message": {"sales_order": "SO-1"}})
        if request.url.path.endswith(".record_pr_item_pricing"):
            data = json.loads(request.content)
            assert json.loads(data["items"])[0]["currency"] == "EUR"
            return httpx.Response(200, json={"message": {"material_request": "MR-1"}})
        if request.url.path == "/api/resource/Company":
            return httpx.Response(200, json={"data": [{"name": "Epower Mfg"}]})
        if request.url.path == "/api/resource/Warehouse":
            return httpx.Response(200, json={"data": [{"name": "Stores - EM"}]})
        if request.url.path == "/api/resource/Price List":
            return httpx.Response(200, json={"data": [{"name": "Standard Selling"}]})
        if request.url.path == "/api/resource/Sales Order" and request.method == "POST":
            return httpx.Response(200, json={"data": {"name": "SAL-ORD-2026-0099", "docstatus": 0}})
        if request.url.path == "/api/resource/Sales Order/SAL-ORD-2026-0099":
            return httpx.Response(200, json={"data": {"name": "SAL-ORD-2026-0099", "docstatus": 1}})
        if request.url.path == "/api/method/epower_erp.api.tracker.list_so_line_trackers":
            return httpx.Response(200, json={"message": [{"name": "TRK-0099"}]})
        if request.url.path == "/api/method/epower_erp.api.bom_review.create_bom_draft_for_tracker":
            return httpx.Response(
                417,
                json={
                    "exc_type": "ValidationError",
                    "_server_messages": json.dumps(
                        [json.dumps({"message": "<b>该销售订单行</b>已存在未驳回 BOM"})]
                    ),
                },
            )
        return httpx.Response(404, json={"message": "Not Found"})

    adapter = ERPNextAdapter(
        base_url="http://erpnext:8000",
        site_name="erp.localhost",
        api_key="k1",
        api_secret="s1",
        transport=httpx.MockTransport(handler),
    )

    from ai_service.interfaces.erp import PricingConfirmItemInput

    assert adapter.confirm_draft(
        "00000000-0000-4000-8000-000000000001",
        "so",
        {"customer": "Customer", "items": [{"item_code": "FG-LOCK-01", "qty": 1}]},
    ) == {"sales_order": "SO-1"}
    adapter.record_pr_item_pricing(
        "TRK-0099",
        [PricingConfirmItemInput(item_code="RM", supplier="S", unit_price=10, currency="EUR")],
    )
    so_res = adapter.create_sales_order(
        SOConfirmInput(
            customer="华东精密客户",
            delivery_date="2026-12-30",
            items=[SOConfirmLineInput(item_code="FG-LOCK-01", qty=10)],
            submit=True,
        )
    )
    assert so_res.sales_order == "SAL-ORD-2026-0099"
    assert so_res.trackers == ["TRK-0099"]
    assert all(req["host"] == "erp.localhost" for req in seen_requests)
    assert all(req["auth"] == "token k1:s1" for req in seen_requests)

    try:
        adapter.create_bom_draft("TRK-0099", [])
        raise AssertionError("Expected ERPAdapterError")
    except Exception as exc:
        from ai_service.interfaces.erp import ERPAdapterError

        assert isinstance(exc, ERPAdapterError)
        assert exc.status_code == 422
        assert "该销售订单行已存在未驳回 BOM" in exc.message


def test_pricing_currency_required_and_mismatch_blocked(tmp_path: Path) -> None:
    client, primary, _, erp, _ = _build_test_client(tmp_path)
    primary.push("invalid")
    draft = client.post(
        "/api/v1/conversions/pricing/draft",
        data={
            "tracker_name": "TRK-0002",
            "raw_text": "RM-STEEL-304 单价10元",
            "allow_fallback": "true",
        },
    ).json()["draft"]
    line = {
        "material_request_item": "MRI-001",
        "item_code": "RM-STEEL-304",
        "supplier": "华南金属供应商",
        "unit_price": 10,
    }
    for extra in ({}, {"currency": "USD"}):
        resp = client.post(
            "/api/v1/conversions/pricing/confirm",
            json={
                "tracker_name": "TRK-0002",
                "draft_id": draft["draft_id"],
                "items": [{**line, **extra}],
            },
        )
        assert 400 <= resp.status_code < 500
        assert not erp.recorded_prices


def test_foreign_quote_preserved_without_cross_currency_deviation(tmp_path: Path) -> None:
    client, primary, _, erp, _ = _build_test_client(tmp_path)
    primary.push("invalid")
    result = client.post(
        "/api/v1/conversions/pricing/draft",
        data={
            "tracker_name": "TRK-0002",
            "allow_fallback": "true",
            "raw_text": "RM-STEEL-304 单价 10 USD",
        },
    )
    assert result.status_code == 200
    draft = result.json()["draft"]
    assert draft["items"][0]["currency"] == "USD"
    assert draft["items"][0]["deviation_pct"] is None
    assert "币种" in "".join(draft["warnings"])
    assert not erp.recorded_prices


def test_model_cannot_relabel_csv_currency(tmp_path: Path) -> None:
    client, primary, _, _, _ = _build_test_client(tmp_path)
    primary.push(
        json.dumps(
            {
                "items": [
                    {
                        "item_code": "RM-STEEL-304",
                        "supplier": "S",
                        "unit_price": 15,
                        "currency": "CNY",
                    }
                ]
            }
        )
    )
    resp = client.post(
        "/api/v1/conversions/pricing/draft",
        data={"tracker_name": "TRK-0002"},
        files={
            "file": (
                "quote.csv",
                b"item_code,supplier,unit_price,currency\nRM-STEEL-304,S,15,USD",
                "text/csv",
            )
        },
    )
    assert resp.json()["draft"]["items"][0]["currency"] == "USD"


def test_so_concurrent_confirmation_survives_retries(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    client, primary, _, erp, _ = _build_test_client(tmp_path)
    payload = {
        "customer": "华东精密客户",
        "delivery_date": "2026-12-30",
        "items": [{"item_code": "FG-LOCK-01", "qty": 2}],
    }

    def draft() -> str:
        primary.push(json.dumps(payload))
        return str(
            client.post(
                "/api/v1/conversions/so/draft", data={"raw_text": "华东精密客户 FG-LOCK-01 2件"}
            ).json()["draft"]["draft_id"]
        )

    key = draft()
    assert key and key != draft()
    body = dict(payload, draft_id=key)
    path = "/api/v1/conversions/so/confirm"
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: client.post(path, json=body), range(2)))
    assert results[0].status_code == results[1].status_code == 200
    assert results[0].json() == results[1].json()
    assert client.post(path, json={**body, "submit": False}).status_code == 409
    assert len(erp.created_sales_orders) == 1
    restarted, _, _, _, _ = _build_test_client(tmp_path, erp=erp)
    assert restarted.post(path, json=body).json() == results[0].json()
    assert len(erp.created_sales_orders) == 1


def test_bom_confirmation_bound_to_tracker_and_finished_item(tmp_path: Path) -> None:
    client, primary, _, erp, _ = _build_test_client(tmp_path)
    items = [{"item_code": "RM-STEEL-304", "qty": 1}]
    primary.push(json.dumps({"finished_item_code": "WRONG", "items": items}))
    draft = client.post(
        "/api/v1/conversions/bom/draft",
        json={
            "tracker_name": "TRK-0001",
            "process_description": "钢板冲压",
        },
    ).json()["draft"]
    assert draft["finished_item_code"] == "FG-LOCK-01"
    body = {
        "draft_id": draft["draft_id"],
        "tracker_name": "TRK-0001",
        "finished_item_code": "FG-LOCK-01",
        "items": items,
    }
    path = "/api/v1/conversions/bom/confirm"
    for change in ({"tracker_name": "TRK-0002"}, {"finished_item_code": "OTHER"}):
        assert client.post(path, json={**body, **change}).status_code == 409
    erp.trackers["TRK-0001"]["item_code"] = "NEW"
    assert client.post(path, json=body).status_code == 409
    assert not erp.created_boms


def test_quote_currency_evidence_and_target_change(tmp_path: Path) -> None:
    client, primary, _, erp, _ = _build_test_client(tmp_path)
    line = {
        "item_code": "RM-STEEL-304",
        "supplier": "华南金属供应商",
        "unit_price": 10,
        "currency": "CNY",
    }
    for text, expected in [
        ("USD RM-STEEL-304 单价10", "USD"),
        ("RM-STEEL-304 10加元", "CAD"),
        ("澳元 RM-STEEL-304 单价10", "AUD"),
        ("RM-STEEL-304 10 AUD", "AUD"),
        ("RM-STEEL-304 单价10", ""),
        ("RM-STEEL-304 USD 10 CAD", ""),
        ("RM-STEEL-304 10美元；RM-SCREW-M4 1元", "USD"),
        ("RM-STEEL-304 10元", "CNY"),
    ]:
        primary.push(json.dumps({"items": [line]}))
        draft = client.post(
            "/api/v1/conversions/pricing/draft", data={"tracker_name": "TRK-0002", "raw_text": text}
        ).json()["draft"]
        assert draft["items"][0]["currency"] == expected, text
    path = "/api/v1/conversions/pricing/confirm"
    body = {"draft_id": draft["draft_id"], "tracker_name": "TRK-0002", "items": [line]}
    assert client.post(path, json={**body, "tracker_name": "TRK-0001"}).status_code == 409
    erp.workbenches["TRK-0002"]["material_request"] = "NEW"
    assert client.post(path, json=body).status_code == 409
    assert not erp.recorded_prices


def test_lost_erp_response_recovers_one_order(tmp_path: Path) -> None:
    from ai_service.interfaces.erp import ERPAdapterError

    class LostResponse(InMemoryERPAdapter):
        lost = True

        def confirm_draft(
            self,
            draft_id: str,
            kind: str,
            payload: dict[str, Any],
            *,
            auth_header: str | None = None,
        ) -> dict[str, Any]:
            saved = super().confirm_draft(draft_id, kind, payload, auth_header=auth_header)
            if self.lost:
                self.lost = False
                raise ERPAdapterError(504, "response lost after commit")
            return saved

    client, primary, _, erp, _ = _build_test_client(tmp_path, erp=LostResponse())
    body = {
        "customer": "华东精密客户",
        "delivery_date": "2026-12-30",
        "items": [{"item_code": "FG-LOCK-01", "qty": 3}],
    }
    primary.push(json.dumps(body))
    draft = client.post(
        "/api/v1/conversions/so/draft", data={"raw_text": "华东精密客户 FG-LOCK-01 3件"}
    ).json()["draft"]
    request = dict(body, draft_id=draft["draft_id"])
    path = "/api/v1/conversions/so/confirm"
    assert client.post(path, json=request).status_code == 504
    assert (
        client.post(path, json=request).json()["sales_order"]
        == erp.created_sales_orders[0]["sales_order"]
    )
    assert len(erp.created_sales_orders) == 1


def test_quote_fallback_prefix_and_ambiguous_currency(tmp_path: Path) -> None:
    client, primary, _, erp, _ = _build_test_client(tmp_path)
    for text, expected in [
        ("CAD RM-STEEL-304 10", "CAD"),
        ("RM-STEEL-304 10澳元", "AUD"),
        ("$ RM-STEEL-304 单价10", ""),
        ("USD RM-STEEL-304 10加元", ""),
    ]:
        primary.push("invalid")
        draft = client.post(
            "/api/v1/conversions/pricing/draft",
            data={
                "tracker_name": "TRK-0002",
                "raw_text": text,
                "allow_fallback": "true",
            },
        ).json()["draft"]
        assert draft["items"][0]["currency"] == expected
        response = client.post(
            "/api/v1/conversions/pricing/confirm",
            json={
                "draft_id": draft["draft_id"],
                "tracker_name": "TRK-0002",
                "items": [
                    {
                        "item_code": "RM-STEEL-304",
                        "supplier": "华南金属供应商",
                        "unit_price": 10,
                        "currency": "CNY",
                    }
                ],
            },
        )
        assert response.status_code == 422
    assert not erp.recorded_prices


def test_price_confirmation_cannot_switch_request_item(tmp_path: Path) -> None:
    client, primary, _, erp, _ = _build_test_client(tmp_path)
    primary.push("invalid")
    draft = client.post(
        "/api/v1/conversions/pricing/draft",
        data={
            "tracker_name": "TRK-0002",
            "raw_text": "RM-STEEL-304 单价10元",
            "allow_fallback": "true",
        },
    ).json()["draft"]
    result = client.post(
        "/api/v1/conversions/pricing/confirm",
        json={
            "draft_id": draft["draft_id"],
            "tracker_name": "TRK-0002",
            "items": [
                {
                    "item_code": "RM-STEEL-304",
                    "supplier": "华南金属供应商",
                    "unit_price": 10,
                    "currency": "CNY",
                    "material_request_item": "MRI-002",
                }
            ],
        },
    )
    assert result.status_code == 409
    assert not erp.recorded_prices
