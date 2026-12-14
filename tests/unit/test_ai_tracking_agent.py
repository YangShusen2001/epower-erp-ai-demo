from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from ai_service.app import create_app
from ai_service.config import AISettings
from ai_service.fakes import FakeLLMProvider, InMemoryERPAdapter
from ai_service.interfaces.knowledge import (
    KnowledgeDocumentInput,
    SQLiteHybridKnowledgeRetriever,
)
from ai_service.interfaces.llm import (
    LLMMessage,
    LLMProviderRouter,
    LLMResponse,
    LLMTimeoutError,
    LLMToolCall,
    OpenAICompatibleLLMProvider,
)
from ai_service.services.audit import AuditLogger
from fastapi.testclient import TestClient


def _build_rich_erp() -> InMemoryERPAdapter:
    now = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
    tomorrow = (now.date() + timedelta(days=1)).isoformat()
    in_5_days = (now.date() + timedelta(days=5)).isoformat()
    in_12_days = (now.date() + timedelta(days=12)).isoformat()

    trackers = [
        {
            "name": "TRK-0001",
            "sales_order": "SAL-ORD-2026-0001",
            "customer": "机密客户甲",
            "item_code": "FG-LOCK-01",
            "item_name": "精密门锁外壳",
            "qty": 30.0,
            "uom": "Nos",
            "delivery_date": in_12_days,
            "current_stage": "采购完成",
            "current_owner_roles": "",
            "blocking_reason": "",
            "stage_entered_at": (now - timedelta(hours=4)).isoformat(),
            "spec_confirm_status": "已通过",
            "sample_confirm_status": "已通过",
            "material_release_status": "已放行",
            "active_bom": "BOM-FG-LOCK-01-001",
            "bom_review_status": "已通过",
            "material_request": "MAT-MR-2026-0001",
            "pricing_status": "已完成",
            "linked_purchase_orders": "PUR-ORD-2026-0001",
            "linked_purchase_orders_list": ["PUR-ORD-2026-0001"],
        },
        {
            "name": "TRK-0002",
            "sales_order": "SAL-ORD-2026-0002",
            "customer": "机密客户乙",
            "item_code": "FG-BRKT-03",
            "item_name": "重型防松支架",
            "qty": 60.0,
            "uom": "Nos",
            "delivery_date": in_5_days,
            "current_stage": "待BOM起草与审核",
            "current_owner_roles": "结构工程师",
            "blocking_reason": "BOM 初版漏配 RM-NUT-M4 被研发主管驳回，等待修订重审",
            "stage_entered_at": (now - timedelta(minutes=75)).isoformat(),
            "spec_confirm_status": "已通过",
            "sample_confirm_status": "已通过",
            "material_release_status": "已放行",
            "active_bom": "BOM-FG-BRKT-03-002",
            "bom_review_status": "草稿",
            "material_request": "",
            "pricing_status": "未开始",
            "history": [
                {
                    "event_time": (now - timedelta(hours=3)).isoformat(),
                    "event_type": "物料放行退回",
                    "from_stage": "待物料放行",
                    "to_stage": "并行研发确认",
                    "actor": "doc.clerk@epower.local",
                    "actor_role": "工程文员",
                    "note": "图纸公差不清晰，退回补确认",
                },
                {
                    "event_time": (now - timedelta(minutes=75)).isoformat(),
                    "event_type": "BOM驳回",
                    "from_stage": "待BOM起草与审核",
                    "to_stage": "待BOM起草与审核",
                    "actor": "rd.lead@epower.local",
                    "actor_role": "研发主管",
                    "note": "漏配 RM-NUT-M4 防松螺母",
                },
            ],
            "bom_review_logs": [
                {
                    "bom_name": "BOM-FG-BRKT-03-001",
                    "revision_no": 1,
                    "action": "驳回",
                    "actor": "rd.lead@epower.local",
                    "action_time": (now - timedelta(minutes=75)).isoformat(),
                    "reason_or_note": "漏配 RM-NUT-M4 防松螺母，振动工况必须配防松螺母",
                    "diff_summary": "初版提交",
                }
            ],
        },
        {
            "name": "TRK-0003",
            "sales_order": "SAL-ORD-2026-0003",
            "customer": "机密客户丙",
            "item_code": "FG-RAIL-05",
            "item_name": "加急重型滑轨",
            "qty": 50.0,
            "uom": "Nos",
            "delivery_date": tomorrow,
            "current_stage": "待单价录入",
            "current_owner_roles": "开发采购",
            "blocking_reason": "仍有 1 项物料未录入采购单价或未指定供应商",
            "stage_entered_at": (now - timedelta(minutes=260)).isoformat(),
            "spec_confirm_status": "已通过",
            "sample_confirm_status": "已通过",
            "material_release_status": "已放行",
            "active_bom": "BOM-FG-RAIL-05-001",
            "bom_review_status": "已通过",
            "material_request": "MAT-MR-2026-0003",
            "pricing_status": "部分录价",
        },
    ]

    workbenches = {
        "TRK-0003": {
            "tracker": "TRK-0003",
            "sales_order": "SAL-ORD-2026-0003",
            "item_code": "FG-RAIL-05",
            "current_stage": "待单价录入",
            "pricing_status": "部分录价",
            "material_request": "MAT-MR-2026-0003",
            "schedule_date": tomorrow,
            "currency": "CNY",
            "items": [
                {
                    "material_request_item": "MRI-301",
                    "item_code": "RM-STEEL-304",
                    "item_name": "304不锈钢板",
                    "qty": 45.0,
                    "uom": "Kg",
                    "schedule_date": tomorrow,
                    "gross_qty": 60.0,
                    "available_qty": 15.0,
                    "on_time_ordered_qty": 0.0,
                    "designated_supplier": "华南金属供应商",
                    "confirmed_rate": 26.5,
                },
                {
                    "material_request_item": "MRI-302",
                    "item_code": "RM-NUT-M4",
                    "item_name": "M4防松螺母",
                    "qty": 200.0,
                    "uom": "Nos",
                    "schedule_date": tomorrow,
                    "gross_qty": 200.0,
                    "available_qty": 0.0,
                    "on_time_ordered_qty": 0.0,
                    "designated_supplier": "",
                    "confirmed_rate": None,
                },
            ],
        }
    }

    erp = InMemoryERPAdapter(
        customers=["机密客户甲", "机密客户乙", "机密客户丙"],
        trackers=trackers,
        workbenches=workbenches,
    )
    erp.bom_diffs["BOM-FG-BRKT-03-002"] = {
        "current_bom": "BOM-FG-BRKT-03-002",
        "previous_bom": "BOM-FG-BRKT-03-001",
        "revision_no": 2,
        "review_status": "草稿",
        "reject_reason": "漏配 RM-NUT-M4 防松螺母",
        "added": [{"item_code": "RM-NUT-M4", "item_name": "M4防松螺母", "qty": 4.0}],
        "removed": [],
        "changed": [],
        "summary": "新增 RM-NUT-M4（单耗 4.0）",
    }
    erp.reminders["TRK-0002"] = {
        "tracker": "TRK-0002",
        "sales_order": "SAL-ORD-2026-0002",
        "timers": [
            {
                "name": "TMR-0002",
                "node_label": "待BOM起草与审核",
                "owner_role": "结构工程师",
                "entered_at": (now - timedelta(minutes=75)).isoformat(),
                "remind_count": 2,
                "is_escalated": 0,
                "is_active": 1,
            }
        ],
        "logs": [
            {
                "name": "RLOG-0002",
                "log_type": "催办",
                "channel": "内部归档",
                "target": "struct.eng@epower.local",
                "delivery_status": "已归档",
                "sent_at": (now - timedelta(minutes=45)).isoformat(),
                "summary": "待BOM起草与审核 催办提醒",
            }
        ],
    }
    erp.reminders["TRK-0003"] = {
        "tracker": "TRK-0003",
        "sales_order": "SAL-ORD-2026-0003",
        "timers": [
            {
                "name": "TMR-0003",
                "node_label": "待单价录入",
                "owner_role": "开发采购",
                "entered_at": (now - timedelta(minutes=260)).isoformat(),
                "remind_count": 4,
                "is_escalated": 1,
                "is_active": 1,
            }
        ],
        "logs": [
            {
                "name": "RLOG-0003",
                "log_type": "超时升级",
                "channel": "内部归档",
                "target": "sourcing@epower.local",
                "delivery_status": "已归档",
                "sent_at": (now - timedelta(minutes=20)).isoformat(),
                "summary": "超过 240 分钟未处理触发升级",
            }
        ],
    }
    return erp


def _build_client(
    tmp_path: Path,
    *,
    primary: FakeLLMProvider | None = None,
    ollama: FakeLLMProvider | None = None,
    erp: InMemoryERPAdapter | None = None,
) -> tuple[
    TestClient,
    FakeLLMProvider,
    FakeLLMProvider,
    InMemoryERPAdapter,
    SQLiteHybridKnowledgeRetriever,
    Path,
]:
    primary_llm = primary or FakeLLMProvider(provider_name="deepseek", model_name="deepseek-chat")
    ollama_llm = ollama or FakeLLMProvider(
        provider_name="ollama", model_name="qwen2.5:7b", is_local=True
    )
    adapter = erp or _build_rich_erp()
    rag = SQLiteHybridKnowledgeRetriever(persist_dir=tmp_path / "rag")
    rag.ingest_document(
        KnowledgeDocumentInput(
            title="防松支架常见 BOM 驳回经验",
            category="常见驳回经验",
            content=(
                "重型防松支架（FG-BRKT-03）在振动工况下必须配套 4 颗 M4 防松螺母（RM-NUT-M4），"
                "曾多次因漏配防松螺母被研发主管驳回。"
            ),
            source_name="KB-REJECT-SOP.md",
            tags=["BOM驳回", "RM-NUT-M4", "防松螺母"],
        )
    )
    audit_path = tmp_path / "audit" / "metrics.jsonl"
    app = create_app(
        settings=AISettings(
            rag_persist_dir=str(tmp_path / "rag"),
            audit_log_path=str(audit_path),
        ),
        llm_router=LLMProviderRouter(primary=primary_llm, ollama=ollama_llm),
        erp_adapter=adapter,
        knowledge_retriever=rag,
        audit_logger=AuditLogger(log_path=audit_path),
    )
    return TestClient(app), primary_llm, ollama_llm, adapter, rag, audit_path


def test_tracking_tools_endpoint_lists_six_read_only_tools(tmp_path: Path) -> None:
    client, _, _, _, _, _ = _build_client(tmp_path)
    resp = client.get("/api/v1/tracking/tools")
    assert resp.status_code == 200
    tools = resp.json()
    assert len(tools) == 6
    assert {t["name"] for t in tools} == {
        "get_active_tracking_queue",
        "get_so_line_detail",
        "get_workflow_return_history",
        "get_bom_version_diff",
        "get_net_shortage_and_pricing_status",
        "get_reminder_records",
    }
    assert all(t["read_only"] is True for t in tools)


def test_openai_compatible_provider_serializes_assistant_tool_calls() -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"summary": "ok"}'}}]},
        )

    provider = OpenAICompatibleLLMProvider(
        base_url="https://api.deepseek.com/v1",
        model_name="deepseek-chat",
        api_key="sk-test",
        transport=httpx.MockTransport(handler),
    )
    provider.complete(
        [
            LLMMessage(role="user", content="check"),
            LLMMessage(
                role="assistant",
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="call_1",
                        name="get_active_tracking_queue",
                        arguments_json='{"only_blocked": true}',
                    )
                ],
            ),
            LLMMessage(role="tool", tool_call_id="call_1", content='{"items": []}'),
        ]
    )
    msgs = captured[0]["messages"]
    assert msgs[1]["tool_calls"][0]["id"] == "call_1"
    assert msgs[1]["tool_calls"][0]["type"] == "function"
    assert msgs[1]["tool_calls"][0]["function"]["name"] == "get_active_tracking_queue"


def test_multi_tool_diagnosis_privacy_scrubbing_and_rag_citations(tmp_path: Path) -> None:
    client, primary, _, _, rag, audit_path = _build_client(tmp_path)
    kb_hits = rag.search("防松螺母 RM-NUT-M4", top_k=2)
    real_source_id = kb_hits[0].source_id

    # Queue sorting: TRK-0003 (tomorrow)->ITEM-001, TRK-0002 (5d)->ITEM-002, TRK-0001->ITEM-003
    primary.push(
        LLMResponse(
            provider="deepseek",
            model="deepseek-chat",
            tool_calls=[
                LLMToolCall(id="c1", name="get_active_tracking_queue", arguments_json="{}"),
                LLMToolCall(
                    id="c2",
                    name="get_so_line_detail",
                    arguments_json='{"ref_id": "ITEM-002"}',
                ),
                LLMToolCall(
                    id="c3",
                    name="get_workflow_return_history",
                    arguments_json='{"ref_id": "ITEM-002"}',
                ),
            ],
        )
    )
    primary.push(
        LLMResponse(
            provider="deepseek",
            model="deepseek-chat",
            tool_calls=[
                LLMToolCall(
                    id="c4",
                    name="get_bom_version_diff",
                    arguments_json='{"ref_id": "ITEM-002"}',
                ),
                LLMToolCall(
                    id="c5",
                    name="get_net_shortage_and_pricing_status",
                    arguments_json='{"ref_id": "ITEM-001"}',
                ),
                LLMToolCall(
                    id="c6",
                    name="get_reminder_records",
                    arguments_json='{"ref_id": "ITEM-002"}',
                ),
            ],
        )
    )
    primary.push(
        json.dumps(
            {
                "summary": (
                    "ITEM-002 因初版 BOM 漏配 RM-NUT-M4 被研发主管驳回，"
                    "现等待结构工程师修订重审。"
                ),
                "recommended_items": [
                    {
                        "ref_id": "ITEM-002",
                        "priority_rank": 1,
                        "root_cause": (
                            "初版 BOM 漏配防松螺母 RM-NUT-M4 被驳回，"
                            "且此前物料放行曾退回一次。"
                        ),
                        "recommended_action": (
                            "结构工程师核对 v2 修订草稿并补充修改说明后"
                            "重新提交研发主管审核。"
                        ),
                        "rag_source_ids": [real_source_id, "KB-FAKE-C99"],
                    }
                ],
                "deferred_items": [
                    {
                        "ref_id": "ITEM-003",
                        "defer_reason": "已完成采购下单，无需催办。",
                    }
                ],
                "reminder_drafts": [
                    {
                        "ref_id": "ITEM-002",
                        "target_role": "结构工程师",
                        "subject": "关于 ITEM-002 BOM 驳回修订的跟进提醒",
                        "message": "请结构工程师尽快确认 ITEM-002 的 v2 BOM 修订并提交重审。",
                    }
                ],
            },
            ensure_ascii=False,
        )
    )

    resp = client.post(
        "/api/v1/tracking/diagnose/TRK-0002",
        json={
            "question": "请诊断 SAL-ORD-2026-0002（客户 机密客户乙）的 BOM 驳回原因并起草催办文案",
            "include_reminder_draft": True,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["focus_tracker"] == "TRK-0002"
    assert body["meta"]["fallback_used"] is False
    assert body["meta"]["fallback_badge"] == ""
    assert body["meta"]["validation_passed"] is True
    assert body["meta"]["privacy_scrubbed"] is True
    assert body["meta"]["rounds_used"] >= 3
    assert body["meta"]["tool_calls_count"] == 6

    # All 6 tools traced
    assert {t["tool_name"] for t in body["tool_traces"]} == {
        "get_active_tracking_queue",
        "get_so_line_detail",
        "get_workflow_return_history",
        "get_bom_version_diff",
        "get_net_shortage_and_pricing_status",
        "get_reminder_records",
    }

    # De-anonymized real facts & drafts, with fabricated RAG citation stripped
    rec = body["ai_analysis"]["recommended_items"][0]
    assert rec["tracker_name"] == "TRK-0002"
    assert rec["sales_order"] == "SAL-ORD-2026-0002"
    assert rec["rag_source_ids"] == [real_source_id]
    assert body["ai_analysis"]["rag_used"] is True
    assert any(c["source_id"] == real_source_id for c in body["ai_analysis"]["rag_citations"])

    assert body["reminder_drafts"][0]["auto_send_allowed"] is False
    assert "SAL-ORD-2026-0002" in body["reminder_drafts"][0]["message"]
    assert body["erp_facts"][0]["fact_verified"] is True

    # Tiered privacy: external LLM must never see real SO/customer/tracker/emails/prices
    serialized_llm_calls = json.dumps(
        [[m.model_dump() for m in call] for call in primary.calls],
        ensure_ascii=False,
    )
    for forbidden in (
        "SAL-ORD-2026-0001",
        "SAL-ORD-2026-0002",
        "SAL-ORD-2026-0003",
        "TRK-0001",
        "TRK-0002",
        "TRK-0003",
        "机密客户甲",
        "机密客户乙",
        "机密客户丙",
        "struct.eng@epower.local",
        "rd.lead@epower.local",
        "26.5",
    ):
        assert forbidden not in serialized_llm_calls

    # Audit log captures tool names without leaking prompt text
    audit_text = audit_path.read_text(encoding="utf-8")
    assert "get_bom_version_diff" in audit_text
    assert "机密客户乙" not in audit_text


def test_negation_immunity_and_ollama_alias_resolution(tmp_path: Path) -> None:
    client, _, ollama, _, _, _ = _build_client(tmp_path)

    # Ollama returns fenced JSON with alias ref_ids ('item-1', 'ITEM_003') and deferred negation
    ollama.push(
        "```json\n"
        + json.dumps(
            {
                "summary": "建议优先处理 item-1，暂不优先处理已完成采购的 ITEM_003。",
                "recommended_items": [
                    {
                        "ref_id": "item-1",
                        "priority_rank": 1,
                        "root_cause": "明天需料且存在缺价卡控，超时已升级。",
                        "recommended_action": "立即联系开发采购录入 RM-NUT-M4 单价与供应商。",
                        "rag_source_ids": [],
                    }
                ],
                "deferred_items": [
                    {
                        "ref_id": "ITEM_003",
                        "defer_reason": "已完成采购下单，不建议今日重复催办，暂缓处理。",
                    }
                ],
                "reminder_drafts": [],
            },
            ensure_ascii=False,
        )
        + "\n```"
    )

    resp = client.post(
        "/api/v1/tracking/query",
        json={
            "question": "明天需料最紧急的是哪笔？不要把已完成的排进推荐。",
            "provider_mode": "ollama",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"]["fallback_used"] is False
    assert [r["tracker_name"] for r in body["ai_analysis"]["recommended_items"]] == ["TRK-0003"]
    assert [d["tracker_name"] for d in body["ai_analysis"]["deferred_items"]] == ["TRK-0001"]


def test_contradictory_negation_in_recommended_action_triggers_fallback(tmp_path: Path) -> None:
    client, primary, _, _, _, _ = _build_client(tmp_path)
    primary.push(
        json.dumps(
            {
                "summary": "矛盾输出测试",
                "recommended_items": [
                    {
                        "ref_id": "ITEM-003",
                        "priority_rank": 1,
                        "root_cause": "已完成订单",
                        "recommended_action": "不要优先处理，暂缓跟进该订单。",
                        "rag_source_ids": [],
                    }
                ],
                "deferred_items": [],
                "reminder_drafts": [],
            },
            ensure_ascii=False,
        )
    )
    resp = client.post(
        "/api/v1/tracking/query",
        json={"question": "哪些订单需要优先跟进？"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"]["fallback_used"] is True
    assert body["meta"]["fallback_badge"] == "已回退规则"
    # Completed TRK-0001 must NOT be in recommended_items after deterministic fallback
    rec_ids = {r["tracker_name"] for r in body["ai_analysis"]["recommended_items"]}
    assert "TRK-0001" not in rec_ids
    assert "TRK-0003" in rec_ids


def test_hallucinated_ref_id_triggers_fallback_badge(tmp_path: Path) -> None:
    client, primary, _, _, _, _ = _build_client(tmp_path)
    primary.push(
        json.dumps(
            {
                "summary": "推荐处理 ITEM-999",
                "recommended_items": [
                    {
                        "ref_id": "ITEM-999",
                        "priority_rank": 1,
                        "root_cause": "不存在的订单",
                        "recommended_action": "立即催办",
                        "rag_source_ids": [],
                    }
                ],
                "deferred_items": [],
                "reminder_drafts": [],
            },
            ensure_ascii=False,
        )
    )
    resp = client.post("/api/v1/tracking/query", json={"question": "明天需料最紧急的是什么？"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"]["fallback_used"] is True
    assert body["meta"]["fallback_badge"] == "已回退规则"
    assert all(
        r["tracker_name"] in {"TRK-0001", "TRK-0002", "TRK-0003"}
        for r in body["ai_analysis"]["recommended_items"]
    )
    assert body["ai_analysis"]["recommended_items"][0]["tracker_name"] == "TRK-0003"


def test_timeout_and_invalid_json_trigger_deterministic_fallback_with_drafts(
    tmp_path: Path,
) -> None:
    client, primary, _, _, _, _ = _build_client(tmp_path)

    primary.push(LLMTimeoutError("model timed out"))
    resp1 = client.post(
        "/api/v1/tracking/query",
        json={"question": "明天需料最紧急的订单是什么？"},
    )
    assert resp1.status_code == 200
    body1 = resp1.json()
    assert body1["meta"]["fallback_used"] is True
    assert body1["meta"]["fallback_badge"] == "已回退规则"
    assert body1["erp_facts"]
    assert body1["reminder_drafts"]
    assert body1["reminder_drafts"][0]["auto_send_allowed"] is False

    primary.push("NOT_VALID_JSON_AT_ALL")
    resp2 = client.post("/api/v1/tracking/diagnose/TRK-0003", json={})
    assert resp2.status_code == 200
    body2 = resp2.json()
    assert body2["meta"]["fallback_used"] is True
    assert body2["meta"]["fallback_badge"] == "已回退规则"
    assert body2["focus_tracker"] == "TRK-0003"
    assert "SAL-ORD-2026-0003" in body2["reminder_drafts"][0]["message"]


def test_runaway_tool_calls_respect_call_budget_and_max_rounds(tmp_path: Path) -> None:
    client, primary, _, _, _, _ = _build_client(tmp_path)
    for idx in range(12):
        primary.push(
            LLMResponse(
                provider="deepseek",
                model="deepseek-chat",
                tool_calls=[
                    LLMToolCall(
                        id=f"loop_{idx}",
                        name="get_active_tracking_queue",
                        arguments_json="{}",
                    )
                ],
            )
        )
    # Final synthesis after tool loop cap
    primary.push(
        json.dumps(
            {
                "summary": "已按预算限制汇总当前队列。",
                "recommended_items": [
                    {
                        "ref_id": "ITEM-001",
                        "priority_rank": 1,
                        "root_cause": "缺价阻塞",
                        "recommended_action": "联系开发采购补录单价",
                        "rag_source_ids": [],
                    }
                ],
                "deferred_items": [],
                "reminder_drafts": [],
            },
            ensure_ascii=False,
        )
    )
    resp = client.post("/api/v1/tracking/query", json={"question": "检查当前队列"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"]["tool_calls_count"] <= 8
    assert body["meta"]["rounds_used"] <= 4


def test_tracking_handles_more_than_eight_trackers_without_key_error(tmp_path: Path) -> None:
    trackers = [
        {
            "name": f"TRK-{idx:04d}",
            "sales_order": f"SAL-ORD-2026-{idx:04d}",
            "customer": "华东客户",
            "item_code": "FG-LOCK-01",
            "item_name": f"五金件-{idx}",
            "qty": 10.0,
            "uom": "Nos",
            "delivery_date": f"2026-12-{10 + idx:02d}",
            "current_stage": "采购完成" if idx >= 10 else "待单价录入",
            "current_owner_roles": "" if idx >= 10 else "开发采购",
            "blocking_reason": "" if idx >= 10 else "待核价",
        }
        for idx in range(1, 13)
    ]
    erp = InMemoryERPAdapter(customers=["华东客户"], trackers=trackers, workbenches={})
    client, primary, _, _, _, _ = _build_client(tmp_path, erp=erp)
    primary.push(
        json.dumps(
            {
                "summary": "已处理 12 条队列。",
                "recommended_items": [
                    {
                        "ref_id": "ITEM-001",
                        "priority_rank": 1,
                        "root_cause": "缺价",
                        "recommended_action": "联系开发采购核价",
                        "rag_source_ids": [],
                    }
                ],
                "deferred_items": [
                    {
                        "ref_id": "ITEM-010",
                        "defer_reason": "已完成采购",
                    },
                    {
                        "ref_id": "ITEM-012",
                        "defer_reason": "已完成采购",
                    },
                ],
                "reminder_drafts": [],
            },
            ensure_ascii=False,
        )
    )
    resp = client.post("/api/v1/tracking/query", json={"question": "检查全部 12 条队列"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["meta"]["fallback_used"] is False
    deferred_ids = {d["tracker_name"] for d in body["ai_analysis"]["deferred_items"]}
    assert deferred_ids == {"TRK-0010", "TRK-0012"}
