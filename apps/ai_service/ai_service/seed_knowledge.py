from __future__ import annotations

import argparse
import json
from typing import Any

import httpx

from ai_service.interfaces.knowledge import (
    KnowledgeDocument,
    KnowledgeDocumentInput,
    KnowledgeRetriever,
)

DEMO_KNOWLEDGE_DOCUMENTS: tuple[KnowledgeDocumentInput, ...] = (
    KnowledgeDocumentInput(
        title="户外及高振动工况五金外壳与支架工艺 SOP",
        category="工程SOP",
        content=(
            "1. 户外及高抗振工况五金外壳（如 FG-LOCK-01）与安装支架（如 FG-BRKT-03）"
            "主体板材必须选用 304 不锈钢板材（RM-STEEL-304），严禁以普通碳钢替代。\n"
            "2. 所有承受振动的 M4 紧固点必须同时配置 M4 内六角不锈钢螺丝（RM-SCREW-M4）"
            "与 M4 尼龙防松螺母（RM-NUT-M4），防止长期振动松脱。\n"
            "3. 户外防水门锁外壳必须配齐 EPDM 耐候密封垫片（RM-GASKET-EPDM），"
            "每套外壳标准用量 2 片。"
        ),
        source_name="SOP-ENG-HW-2026.md",
        tags=["304不锈钢", "防松螺母", "RM-NUT-M4", "RM-STEEL-304", "FG-LOCK-01", "FG-BRKT-03"],
    ),
    KnowledgeDocumentInput(
        title="典型五金成品历史 BOM 案例库（门锁/合页/支架/滑轨）",
        category="历史BOM案例",
        content=(
            "【案例一：FG-LOCK-01 精密智能门锁外壳】"
            "标准单耗配比：RM-STEEL-304（304不锈钢板材）2.0 Kg + "
            "RM-GASKET-EPDM（EPDM耐候密封垫片）2.0 Nos。\n"
            "【案例二：FG-HINGE-02 重型304不锈钢合页】"
            "标准单耗配比：RM-STEEL-304（304不锈钢板材）1.2 Kg + "
            "RM-SCREW-M4（M4内六角不锈钢螺丝）6.0 Nos。\n"
            "【案例三：FG-BRKT-03 高抗振防松安装支架】"
            "标准单耗配比：RM-STEEL-304 1.5 Kg + RM-SCREW-M4 4.0 Nos + RM-NUT-M4 4.0 Nos。\n"
            "【案例四：FG-RAIL-05 加急重载抽屉滑轨】"
            "标准单耗配比：RM-STEEL-304 3.5 Kg + RM-NUT-M4 8.0 Nos。"
        ),
        source_name="BOM-HISTORY-2026.md",
        tags=["历史BOM", "FG-LOCK-01", "FG-HINGE-02", "FG-BRKT-03", "FG-RAIL-05"],
    ),
    KnowledgeDocumentInput(
        title="常见 BOM 驳回经验与物料放行退回高频原因汇总",
        category="常见驳回经验",
        content=(
            "1. 漏配防松螺母（RM-NUT-M4）：结构工程师起草高抗振支架（FG-BRKT-03）或滑轨时，"
            "常只录 M4 螺丝（RM-SCREW-M4）而遗漏 M4 尼龙防松螺母（RM-NUT-M4），"
            "研发主管审核时必驳回。\n"
            "2. 漏配密封垫片（RM-GASKET-EPDM）：户外门锁外壳未列密封垫片会被直接驳回。\n"
            "3. 物料放行退回常见原因：符方图纸公差未标注或样板确认未附打样照片，"
            "工程文员退回后需研发补齐确认再流转。"
        ),
        source_name="REJECT-LESSONS-2026.md",
        tags=["BOM驳回", "物料放行退回", "RM-NUT-M4", "RM-GASKET-EPDM", "FG-BRKT-03"],
    ),
    KnowledgeDocumentInput(
        title="采购缺价卡控与临期加急需料协同规范",
        category="工程SOP",
        content=(
            "1. 采购请购单（PR）中任意缺口物料缺少有效采购单价或未指定供应商时，"
            "系统硬性拦截执行采购转单，防止无价下单。\n"
            "2. 对距需用日 <= 1 天（明天需料）或单节点等待超过 240 分钟已超时升级的订单行，"
            "跟单与开发采购须优先核价（如 RM-NUT-M4、RM-SPRING-01），"
            "并由执行采购按供应商拆单提交 PO。"
        ),
        source_name="SOP-PROCUREMENT-GATE.md",
        tags=["缺价卡控", "明天需料", "超时升级", "RM-NUT-M4", "RM-SPRING-01"],
    ),
)


def seed_knowledge_base_local(retriever: KnowledgeRetriever) -> dict[str, Any]:
    """Idempotently seed demo engineering knowledge documents directly into a KnowledgeRetriever."""
    existing_titles = {doc.title for doc in retriever.list_documents()}
    created: list[KnowledgeDocument] = []
    skipped: list[str] = []
    for doc_input in DEMO_KNOWLEDGE_DOCUMENTS:
        if doc_input.title in existing_titles:
            skipped.append(doc_input.title)
            continue
        created.append(retriever.ingest_document(doc_input))
    return {
        "created_count": len(created),
        "skipped_count": len(skipped),
        "created_titles": [d.title for d in created],
        "skipped_titles": skipped,
    }


def seed_knowledge_base_http(base_url: str, *, timeout_seconds: float = 15.0) -> dict[str, Any]:
    """Idempotently seed demo engineering knowledge documents over AI Service HTTP API."""
    root = base_url.rstrip("/")
    with httpx.Client(timeout=timeout_seconds) as client:
        list_resp = client.get(f"{root}/api/v1/knowledge/documents")
        list_resp.raise_for_status()
        existing_docs = list_resp.json().get("documents") or []
        existing_titles = {str(d.get("title") or "") for d in existing_docs}

        created_titles: list[str] = []
        skipped_titles: list[str] = []
        for doc_input in DEMO_KNOWLEDGE_DOCUMENTS:
            if doc_input.title in existing_titles:
                skipped_titles.append(doc_input.title)
                continue
            post_resp = client.post(
                f"{root}/api/v1/knowledge/documents",
                json=doc_input.model_dump(),
            )
            post_resp.raise_for_status()
            created_titles.append(doc_input.title)

    return {
        "created_count": len(created_titles),
        "skipped_count": len(skipped_titles),
        "created_titles": created_titles,
        "skipped_titles": skipped_titles,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed engineering knowledge base via AI Service.")
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8100",
        help="AI Service base URL (default: http://127.0.0.1:8100)",
    )
    args = parser.parse_args()
    summary = seed_knowledge_base_http(args.base_url)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
