from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from ai_service.interfaces.knowledge import (
    KnowledgeDocumentInput,
    SQLiteHybridKnowledgeRetriever,
)
from ai_service.interfaces.llm import (
    LLMMessage,
    LLMProviderRouter,
    LLMRequestOptions,
    LLMTimeoutError,
    OpenAICompatibleLLMProvider,
)
from ai_service.interfaces.tools import ReadOnlyTool, ToolExecutionError, ToolRegistry
from ai_service.services.file_parser import parse_unstructured_input
from openpyxl import Workbook

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_no_langchain_or_langgraph_in_ai_service() -> None:
    ai_root = REPO_ROOT / "apps" / "ai_service"
    for path in ai_root.rglob("*"):
        if not path.is_file() or path.suffix not in (".py", ".txt", ".toml"):
            continue
        text = path.read_text(encoding="utf-8").lower()
        assert "langchain" not in text, f"Forbidden langchain reference in {path}"
        assert "langgraph" not in text, f"Forbidden langgraph reference in {path}"


def test_llm_provider_switching_and_timeout_retry() -> None:
    captured: list[dict[str, Any]] = []
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        captured.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("Authorization", ""),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"ok": true}',
                            "tool_calls": [
                                {
                                    "id": "tc_1",
                                    "function": {
                                        "name": "list_so_line_trackers",
                                        "arguments": '{"sales_order":"SO-1"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    deepseek = OpenAICompatibleLLMProvider(
        base_url="https://api.deepseek.com/v1",
        model_name="deepseek-chat",
        api_key="sk-test-secret",
        transport=transport,
    )
    gemini = OpenAICompatibleLLMProvider(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        model_name="gemini-2.5-flash",
        api_key="gm-test-secret",
        transport=transport,
    )
    ollama = OpenAICompatibleLLMProvider(
        base_url="http://localhost:11434/v1",
        model_name="qwen2.5:7b",
        api_key="ollama",
        is_local=True,
        transport=transport,
    )

    router = LLMProviderRouter(primary=deepseek, ollama=ollama, default_mode="openai_compatible")
    assert router.resolve("default").provider_name == "deepseek"
    assert router.resolve("ollama").provider_name == "ollama"
    assert router.resolve("ollama").is_local is True
    described = router.describe()
    assert "sk-test-secret" not in json.dumps(described)

    resp = router.resolve("default").complete(
        [LLMMessage(role="user", content="hello")],
        options=LLMRequestOptions(json_mode=True),
    )
    assert resp.provider == "deepseek"
    assert resp.tool_calls[0].name == "list_so_line_trackers"
    assert captured[0]["body"]["response_format"] == {"type": "json_object"}

    gemini_resp = gemini.complete([LLMMessage(role="user", content="hi")])
    assert gemini_resp.provider == "gemini"
    assert attempts == 2

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    timeout_provider = OpenAICompatibleLLMProvider(
        base_url="https://api.openai.com/v1",
        model_name="gpt-4o-mini",
        api_key="sk-123",
        max_retries=1,
        transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(LLMTimeoutError):
        timeout_provider.complete([LLMMessage(role="user", content="ping")])


def test_tool_registry_enforces_read_only_and_call_cap() -> None:
    registry = ToolRegistry(max_tool_calls=2)
    with pytest.raises(ValueError, match="只读"):
        registry.register(
            ReadOnlyTool(
                name="mutate_erp",
                description="bad",
                parameters_schema={"type": "object", "properties": {}},
                handler=lambda _args, _auth: None,
                read_only=False,
            )
        )

    registry.register(
        ReadOnlyTool(
            name="lookup_tracker",
            description="只读查询",
            parameters_schema={"type": "object", "properties": {"id": {"type": "string"}}},
            handler=lambda args, _auth: {"id": args.get("id")},
        )
    )
    schemas = registry.get_openai_tool_schemas()
    assert len(schemas) == 1
    assert schemas[0]["function"]["name"] == "lookup_tracker"

    res, trace = registry.execute("lookup_tracker", '{"id": "TRK-1"}', call_count=0)
    assert res == {"id": "TRK-1"}
    assert trace.ok is True

    with pytest.raises(ToolExecutionError, match="最大工具调用次数"):
        registry.execute("lookup_tracker", {}, call_count=2)


def test_sqlite_hybrid_rag_persistence_search_and_delete(tmp_path: Path) -> None:
    rag_dir = tmp_path / "rag"
    retriever = SQLiteHybridKnowledgeRetriever(
        persist_dir=rag_dir, chunk_size=140, chunk_overlap=20
    )
    doc1 = retriever.ingest_document(
        KnowledgeDocumentInput(
            title="户外智能门锁外壳工艺 SOP",
            category="工程SOP",
            content=(
                "户外门锁外壳 FG-LOCK-01 必须采用 304 不锈钢板 RM-STEEL-304（单耗 0.85 Kg），"
                "配套使用 4 颗 M4 防松螺丝 RM-SCREW-M4 并涂覆防松胶。"
            ),
            source_name="SOP-ENG-2026.md",
            tags=["304不锈钢", "门锁", "防松"],
        )
    )
    doc2 = retriever.ingest_document(
        KnowledgeDocumentInput(
            title="常见 BOM 驳回经验汇总",
            category="常见驳回经验",
            content="历史驳回原因：结构件漏配 M4 防松螺母 RM-NUT-M4 导致振动测试不合格。",
            source_name="REJECT-LOG.txt",
            tags=["驳回", "螺母"],
        )
    )
    assert doc1.chunk_count >= 1
    assert len(retriever.list_documents()) == 2

    # Re-open from disk to prove persistence
    reloaded = SQLiteHybridKnowledgeRetriever(persist_dir=rag_dir)
    hits = reloaded.search("门锁外壳 RM-STEEL-304 304不锈钢", top_k=3)
    assert hits
    assert hits[0].doc_id == doc1.doc_id
    assert hits[0].source_id.startswith(f"KB-{doc1.doc_id[:8]}-C")

    filtered = reloaded.search("防松螺母 RM-NUT-M4", top_k=3, category="常见驳回经验")
    assert len(filtered) == 1
    assert filtered[0].doc_id == doc2.doc_id

    assert reloaded.delete_document(doc1.doc_id) is True
    assert reloaded.get_document(doc1.doc_id) is None


def test_file_parser_supports_txt_csv_xlsx_and_rejects_unsupported() -> None:
    csv_bytes = "item_code,qty,unit_price\nRM-STEEL-304,10,25.5\n".encode("gbk")
    parsed_csv = parse_unstructured_input(filename="quote.csv", file_bytes=csv_bytes)
    assert parsed_csv.kind == "csv"
    assert len(parsed_csv.table_rows) == 1
    assert parsed_csv.table_rows[0]["item_code"] == "RM-STEEL-304"

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["customer", "item_code", "qty", "delivery_date"])
    ws.append(["华东精密客户", "FG-LOCK-01", 50, "2026-12-30"])
    buf = io.BytesIO()
    wb.save(buf)
    parsed_xlsx = parse_unstructured_input(filename="order.xlsx", file_bytes=buf.getvalue())
    assert parsed_xlsx.kind == "xlsx"
    assert parsed_xlsx.table_rows[0]["item_code"] == "FG-LOCK-01"

    with pytest.raises(ValueError, match="不支持的文件格式"):
        parse_unstructured_input(filename="bad.exe", file_bytes=b"123")
