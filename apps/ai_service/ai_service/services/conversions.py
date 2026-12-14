from __future__ import annotations

import json
import re
import time
from datetime import date
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from ai_service.interfaces.erp import (
    ERPAdapter,
    ERPAdapterError,
    MasterDataSnapshot,
)
from ai_service.interfaces.knowledge import KnowledgeChunkHit, KnowledgeRetriever
from ai_service.interfaces.llm import (
    LLMError,
    LLMMessage,
    LLMProvider,
    LLMProviderRouter,
    LLMRequestOptions,
    RequestedProviderMode,
)
from ai_service.schemas.common import ConversionMeta, PrivacyNotice
from ai_service.schemas.conversions import (
    BOMConfirmRequest,
    BOMConfirmResponse,
    BOMConvertRequest,
    BOMConvertResponse,
    BOMDraft,
    BOMDraftLine,
    DeviationLevel,
    PricingConfirmRequest,
    PricingConfirmResponse,
    PricingConvertResponse,
    PricingDraft,
    PricingDraftLine,
    SOConfirmRequest,
    SOConfirmResponse,
    SOConvertResponse,
    SODraft,
    SODraftLine,
)
from ai_service.services.audit import AuditLogger
from ai_service.services.drafts import DraftStore
from ai_service.services.file_parser import ParsedSourceInput

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_ITEM_CODE_RE = re.compile(r"\b([A-Z]{2,}[A-Z0-9_-]{1,})\b")
_ISO_DATE_RE = re.compile(r"\b(20\d{2}[-/]\d{1,2}[-/]\d{1,2})\b")
_NUMBER_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")


class SchemaValidationError(Exception):
    """Raised when LLM output fails Pydantic schema validation and fallback is disabled."""


class _LLMSODraftLine(BaseModel):
    item_code: str = Field(min_length=1)
    item_name: str = ""
    qty: float = Field(gt=0)
    uom: str = "Nos"
    delivery_date: str | None = None
    rate: float | None = Field(default=None, ge=0)
    notes: str = ""

    @field_validator("delivery_date")
    @classmethod
    def _valid_date(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        cleaned = v.strip().replace("/", "-")
        date.fromisoformat(cleaned)
        return cleaned


class _LLMSODraftPayload(BaseModel):
    customer: str = ""
    delivery_date: str | None = None
    remarks: str = ""
    items: list[_LLMSODraftLine] = Field(min_length=1)
    missing_fields: list[str] = Field(default_factory=list)

    @field_validator("delivery_date")
    @classmethod
    def _valid_order_date(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        cleaned = v.strip().replace("/", "-")
        date.fromisoformat(cleaned)
        return cleaned


class _LLMBOMDraftLine(BaseModel):
    item_code: str = Field(min_length=1)
    item_name: str = ""
    qty: float = Field(gt=0)
    uom: str = "Nos"
    source_citation: str = ""
    rationale: str = ""


class _LLMBOMDraftPayload(BaseModel):
    finished_item_code: str = ""
    items: list[_LLMBOMDraftLine] = Field(min_length=1)
    engineering_notes: str = ""
    missing_fields: list[str] = Field(default_factory=list)


class _LLMPricingDraftLine(BaseModel):
    item_code: str = Field(min_length=1)
    supplier: str = ""
    unit_price: float = Field(gt=0)
    currency: str = ""
    notes: str = ""


class _LLMPricingDraftPayload(BaseModel):
    items: list[_LLMPricingDraftLine] = Field(min_length=1)
    missing_fields: list[str] = Field(default_factory=list)


def _strip_code_fences(raw: str) -> str:
    return _CODE_FENCE_RE.sub("", raw.strip()).strip()


def _build_privacy_notice(provider: LLMProvider) -> PrivacyNotice:
    if provider.is_local:
        msg = (
            f"当前使用本地 Ollama（{provider.model_name}），输入原文仅在本机/内网处理，"
            "不会外发至公有云；所有草案仍须人工核对确认后才可写入 ERPNext。"
        )
    else:
        msg = (
            f"隐私提示：您粘贴或上传的文本/表格原文将发送至外部模型 {provider.provider_name}"
            f"（{provider.model_name}）用于结构化提取。"
            "如含敏感报价或图纸参数，可随时一键切换为本地 Ollama；"
            "系统绝不跳过人工确认自动落库。"
        )
    return PrivacyNotice(
        provider=provider.provider_name,
        model=provider.model_name,
        is_local=provider.is_local,
        message=msg,
        supports_ollama_switch=True,
    )


def _parse_positive_float(raw: str | None) -> float | None:
    if not raw:
        return None
    m = _NUMBER_RE.search(raw.replace(",", ""))
    if not m:
        return None
    val = float(m.group(0))
    return val if val > 0 else None


def _pick_row_value(row: dict[str, str], keys: tuple[str, ...]) -> str:
    lowered = {k.lower().strip(): v.strip() for k, v in row.items()}
    for candidate in keys:
        if candidate.lower() in lowered and lowered[candidate.lower()]:
            return lowered[candidate.lower()]
    for k, v in lowered.items():
        if any(candidate.lower() in k for candidate in keys) and v:
            return v
    return ""


def _normalize_date_str(raw: str) -> str | None:
    m = _ISO_DATE_RE.search(raw)
    if not m:
        return None
    parts = [int(p) for p in m.group(1).replace("/", "-").split("-")]
    try:
        return date(parts[0], parts[1], parts[2]).isoformat()
    except ValueError:
        return None


def _fallback_parse_so(parsed: ParsedSourceInput, master: MasterDataSnapshot) -> SODraft:
    items: list[SODraftLine] = []
    customer = ""
    delivery_date: str | None = None
    known_items = {it["item_code"]: it for it in master.items}

    if parsed.table_rows:
        for row in parsed.table_rows:
            if not customer:
                customer = _pick_row_value(row, ("customer", "客户", "客户名称", "买方"))
            if not delivery_date:
                delivery_date = _normalize_date_str(
                    _pick_row_value(row, ("delivery_date", "交期", "交货日期", "需求日期"))
                )
            code = _pick_row_value(
                row, ("item_code", "物料编码", "成品编码", "料号", "sku", "产品编码")
            )
            name = _pick_row_value(row, ("item_name", "物料名称", "成品名称", "品名", "描述"))
            qty = _parse_positive_float(_pick_row_value(row, ("qty", "数量", "订购数量")))
            uom = _pick_row_value(row, ("uom", "单位")) or "Nos"
            rate = _parse_positive_float(_pick_row_value(row, ("rate", "单价", "含税单价")))
            if code and qty is not None:
                matched = code in known_items
                items.append(
                    SODraftLine(
                        item_code=code,
                        item_name=name or known_items.get(code, {}).get("item_name", ""),
                        qty=qty,
                        uom=uom,
                        delivery_date=delivery_date,
                        rate=rate,
                        matched_in_erp=matched,
                    )
                )
    else:
        for cust in master.customers:
            if cust in parsed.raw_text:
                customer = cust
                break
        if not customer:
            cust_match = re.search(r"(?:客户|Customer)[：:\s]+([^\n\r，,]+)", parsed.raw_text)
            if cust_match:
                customer = cust_match.group(1).strip()
        delivery_date = _normalize_date_str(parsed.raw_text)

        for line_text in parsed.raw_text.splitlines():
            code_match = _ITEM_CODE_RE.search(line_text)
            if not code_match:
                continue
            code = code_match.group(1)
            after_code = line_text[code_match.end() :]
            qty_match = re.search(
                r"(?:数量|qty|[x*×])\s*[:：]?\s*(\d+(?:\.\d+)?)", after_code, re.I
            )
            if not qty_match:
                qty_match = re.search(
                    r"(\d+(?:\.\d+)?)\s*(?:pcs|个|件|套|台|nos)", after_code, re.I
                )
            qty = float(qty_match.group(1)) if qty_match else None
            if qty is not None and qty > 0:
                matched = code in known_items
                items.append(
                    SODraftLine(
                        item_code=code,
                        item_name=known_items.get(code, {}).get("item_name", ""),
                        qty=qty,
                        uom=known_items.get(code, {}).get("uom", "Nos"),
                        delivery_date=delivery_date,
                        matched_in_erp=matched,
                    )
                )

    missing: list[str] = []
    if not customer:
        missing.append("客户（customer）")
    if not delivery_date:
        missing.append("交期（delivery_date）")
    if not items:
        missing.append("至少一条有效成品及正数数量（items）")

    return SODraft(
        customer=customer,
        customer_matched_in_erp=customer in set(master.customers),
        delivery_date=delivery_date,
        remarks="由确定性规则回退解析生成，请人工核对字段后确认。",
        items=items,
        missing_fields=missing,
        warnings=["模型响应异常或未通过 Schema 校验，已回退规则解析。"],
    )


def _fallback_parse_bom(
    req: BOMConvertRequest,
    citations: list[KnowledgeChunkHit],
    master: MasterDataSnapshot,
    finished_code: str,
) -> BOMDraft:
    known_items = {it["item_code"]: it for it in master.items}
    items: list[BOMDraftLine] = []
    seen: set[str] = set()

    combined_sources: list[tuple[str, str]] = [("", req.process_description)] + [
        (hit.source_id, hit.snippet) for hit in citations
    ]
    for source_id, text in combined_sources:
        for line in text.splitlines():
            for match in _ITEM_CODE_RE.finditer(line):
                code = match.group(1)
                if code == finished_code or code in seen or code.startswith("KB-"):
                    continue
                if code not in known_items and not code.startswith(("RM-", "MAT-", "COMP-")):
                    continue
                tail = line[match.end() :]
                qty_m = re.search(r"(\d+(?:\.\d+)?)", tail)
                qty = float(qty_m.group(1)) if qty_m and float(qty_m.group(1)) > 0 else 1.0
                seen.add(code)
                items.append(
                    BOMDraftLine(
                        item_code=code,
                        item_name=known_items.get(code, {}).get("item_name", ""),
                        qty=qty,
                        uom=known_items.get(code, {}).get("uom", "Nos"),
                        matched_in_erp=code in known_items,
                        source_citation=source_id,
                        rationale="规则回退：从工艺描述或命中工程知识片段提取",
                    )
                )

    missing = [] if items else ["未能提取有效子物料编码，请手工补充子物料与单耗"]
    return BOMDraft(
        tracker_name=req.tracker_name or "",
        finished_item_code=finished_code,
        items=items,
        engineering_notes="已回退规则解析，请结合右侧 RAG 引用片段核对子物料与单耗。",
        missing_fields=missing,
        warnings=["模型响应异常或未通过 Schema 校验，已回退规则解析。"],
    )


_CURRENCY_ALIASES = {
    "加元": "CAD",
    "加币": "CAD",
    "加拿大元": "CAD",
    "C$": "CAD",
    "CA$": "CAD",
    "澳元": "AUD",
    "澳币": "AUD",
    "澳大利亚元": "AUD",
    "A$": "AUD",
    "AU$": "AUD",
    "人民币": "CNY",
    "RMB": "CNY",
    "￥": "CNY",
    "美元": "USD",
    "美金": "USD",
    "US$": "USD",
    "日元": "JPY",
    "港元": "HKD",
    "港币": "HKD",
    "欧元": "EUR",
    "英镑": "GBP",
    "新加坡元": "SGD",
    "新西兰元": "NZD",
    "新台币": "TWD",
    "€": "EUR",
    "£": "GBP",
    "$": "",
    "¥": "",
}
_CURRENCY_TOKEN = re.compile(
    "|".join(re.escape(k) for k in sorted(_CURRENCY_ALIASES, key=len, reverse=True))
    + r"|(?<![A-Z_-])(?:CNY|USD|EUR|JPY|CAD|AUD|HKD|GBP|SGD|NZD|TWD|CHF)(?![A-Z_-])"
    + r"|(?<![\u4e00-\u9fff])元"
)


def _quote_currency(text: str) -> str:
    codes = {
        _CURRENCY_ALIASES.get(token, "CNY" if token == "元" else token)
        for token in _CURRENCY_TOKEN.findall(text.upper())
    }
    return codes.pop() if len(codes) == 1 else ""


def _quote_parts(text: str) -> list[str]:
    return re.split(r"[；;\n]|[，,](?=\s*(?:[A-Z]{3}\s+)?[A-Z0-9]+[-_])", text)


def _source_currency(text: str, code: str) -> str:
    pattern = re.compile(r"(?<![A-Z0-9_-])" + re.escape(code) + r"(?![A-Z0-9_-])", re.I)
    matches = {
        _quote_currency(pattern.sub(" ", part))
        for part in _quote_parts(text)
        if pattern.search(part)
    }
    return matches.pop() if len(matches) == 1 else ""


def _fallback_parse_pricing(
    tracker_name: str,
    mr_name: str,
    parsed: ParsedSourceInput,
    pr_items_by_code: dict[str, dict[str, Any]],
) -> PricingDraft:
    lines: list[PricingDraftLine] = []
    if parsed.table_rows:
        for row in parsed.table_rows:
            code = _pick_row_value(row, ("item_code", "物料编码", "料号", "sku"))
            supplier = _pick_row_value(row, ("supplier", "供应商", "报价厂商"))
            price = _parse_positive_float(
                _pick_row_value(row, ("unit_price", "price", "rate", "单价", "含税单价", "报价"))
            )
            currency = _pick_row_value(row, ("currency", "币种")).strip().upper()
            if code and price is not None:
                lines.append(
                    PricingDraftLine(
                        item_code=code,
                        supplier=supplier,
                        unit_price=price,
                        currency=currency,
                        notes="规则回退表格提取",
                    )
                )
    else:
        default_supplier = ""
        sup_m = re.search(r"(?:供应商|Supplier)[：:\s]+([^\n\r，,]+)", parsed.raw_text)
        if sup_m:
            default_supplier = sup_m.group(1).strip()
        for raw_line in _quote_parts(parsed.raw_text):
            code = next(
                (c for c in sorted(pr_items_by_code, key=len, reverse=True) if c in raw_line), ""
            )
            if not code:
                candidate = _ITEM_CODE_RE.search(_CURRENCY_TOKEN.sub(" ", raw_line))
                if not candidate:
                    continue
                code = candidate.group(1)
            tail = raw_line.split(code, 1)[1]
            price_m = re.search(
                r"(?:单价|报价)?\s*[:：]?\s*(\d+(?:\.\d+)?)", _CURRENCY_TOKEN.sub(" ", tail)
            )
            if not price_m:
                continue
            price = float(price_m.group(1))
            if price > 0:
                lines.append(
                    PricingDraftLine(
                        item_code=code,
                        supplier=default_supplier,
                        unit_price=price,
                        currency=_quote_currency(tail),
                        notes="规则回退文本提取",
                    )
                )

    missing = []
    if not lines:
        missing.append("未能从报价内容提取有效单价行（需包含物料编码及正数单价）")
    elif any(not line.supplier for line in lines):
        missing.append("部分报价行缺少供应商，请人工补全后确认")

    matched_codes = {line.item_code for line in lines}
    unmatched_pr = [code for code in pr_items_by_code if code not in matched_codes]
    return PricingDraft(
        tracker_name=tracker_name,
        material_request=mr_name,
        items=lines,
        unmatched_pr_items=unmatched_pr,
        missing_fields=missing,
        warnings=["模型响应异常或未通过 Schema 校验，已回退规则解析。"],
    )


def _compute_price_deviation(
    unit_price: float,
    historical_refs: list[dict[str, Any]],
) -> tuple[float | None, float | None, float | None, DeviationLevel, str]:
    valid_rates = [
        float(ref["rate"])
        for ref in historical_refs
        if isinstance(ref.get("rate"), (int, float)) and float(ref["rate"]) > 0
    ]
    if not valid_rates:
        return None, None, None, "no_history", "无历史采购价参考，请人工核价"

    latest = round(valid_rates[0], 4)
    avg = round(sum(valid_rates) / len(valid_rates), 4)
    baseline = latest
    pct = round(((unit_price - baseline) / baseline) * 100.0, 2)
    abs_pct = abs(pct)
    direction = "上浮" if pct > 0 else ("下浮" if pct < 0 else "持平")

    if abs_pct >= 20.0:
        level: DeviationLevel = "high"
        note = f"明显偏差提醒：较最近历史价 {latest} {direction} {abs_pct:.1f}%，请重点复核"
    elif abs_pct >= 10.0:
        level = "warning"
        note = f"价格波动提示：较最近历史价 {latest} {direction} {abs_pct:.1f}%"
    else:
        level = "normal"
        note = f"价格处于历史参考区间（最近历史价 {latest}，偏差 {pct:+.1f}%）"
    return latest, avg, pct, level, note


class ConversionService:
    """Orchestrates the 3 AI-assisted conversions with strict human confirmation gates."""

    def __init__(
        self,
        *,
        llm_router: LLMProviderRouter,
        erp_adapter: ERPAdapter,
        knowledge_retriever: KnowledgeRetriever,
        audit_logger: AuditLogger,
        drafts: DraftStore,
    ) -> None:
        self.llm_router = llm_router
        self.erp_adapter = erp_adapter
        self.knowledge_retriever = knowledge_retriever
        self.audit_logger = audit_logger
        self.drafts = drafts

    def draft_sales_order(
        self,
        parsed: ParsedSourceInput,
        *,
        provider_mode: RequestedProviderMode = "default",
        allow_fallback: bool = True,
        auth_header: str | None = None,
    ) -> SOConvertResponse:
        start = time.perf_counter()
        provider = self.llm_router.resolve(provider_mode)
        master = self.erp_adapter.get_master_data(auth_header=auth_header)
        known_items = {it["item_code"]: it for it in master.items}
        known_customers = set(master.customers)

        system_prompt = (
            "你是离散五金制造企业的 ERP 录单助手。请从用户提供的客户文本或表格中"
            "提取销售订单（SO）草案。\n"
            "必须严格返回单个 JSON 对象，格式如下：\n"
            '{"customer": "客户名称", "delivery_date": "YYYY-MM-DD或null", "remarks": "备注", '
            '"items": [{"item_code": "成品编码", "item_name": "名称", "qty": 正数, "uom": "Nos", '
            '"delivery_date": "YYYY-MM-DD或null", "rate": 非负数字或null, "notes": ""}], '
            '"missing_fields": ["缺失字段说明"]}\n'
            f"已知 ERP 客户列表参考：{', '.join(master.customers[:30]) or '无'}\n"
            f"已知 ERP 物料列表参考：{', '.join(list(known_items.keys())[:40]) or '无'}\n"
            "严禁编造不存在的数量；qty 必须 > 0；日期格式必须为 YYYY-MM-DD。"
        )

        validation_passed = True
        fallback_used = False
        draft: SODraft

        try:
            resp = provider.complete(
                [
                    LLMMessage(role="system", content=system_prompt),
                    LLMMessage(role="user", content=parsed.raw_text),
                ],
                options=LLMRequestOptions(temperature=0.0, json_mode=True),
            )
            payload_dict = json.loads(_strip_code_fences(resp.content))
            validated = _LLMSODraftPayload.model_validate(payload_dict)

            lines: list[SODraftLine] = []
            for row in validated.items:
                code = row.item_code.strip()
                erp_info = known_items.get(code, {})
                lines.append(
                    SODraftLine(
                        item_code=code,
                        item_name=row.item_name.strip() or erp_info.get("item_name", ""),
                        qty=row.qty,
                        uom=row.uom.strip() or erp_info.get("uom", "Nos"),
                        delivery_date=row.delivery_date or validated.delivery_date,
                        rate=row.rate,
                        matched_in_erp=code in known_items,
                        notes=row.notes.strip(),
                    )
                )

            missing = list(validated.missing_fields)
            customer_name = validated.customer.strip()
            if not customer_name and "客户" not in "".join(missing):
                missing.append("客户（customer）")
            if not validated.delivery_date and "交期" not in "".join(missing):
                missing.append("交期（delivery_date）")

            warnings: list[str] = []
            if customer_name and customer_name not in known_customers:
                warnings.append(
                    f"客户「{customer_name}」暂未匹配 ERPNext 主数据，确认写入前请核对。"
                )
            unmatched_items = [line.item_code for line in lines if not line.matched_in_erp]
            if unmatched_items:
                warnings.append(f"以下物料编码暂未在 ERPNext 匹配：{', '.join(unmatched_items)}")

            draft = SODraft(
                customer=customer_name,
                customer_matched_in_erp=customer_name in known_customers,
                delivery_date=validated.delivery_date,
                remarks=validated.remarks.strip(),
                items=lines,
                missing_fields=missing,
                warnings=warnings,
            )
        except (LLMError, json.JSONDecodeError, ValidationError, ValueError) as exc:
            validation_passed = False
            if not allow_fallback:
                latency_ms = int((time.perf_counter() - start) * 1000)
                self.audit_logger.record(
                    endpoint="/api/v1/conversions/so/draft",
                    provider=provider.provider_name,
                    model=provider.model_name,
                    latency_ms=latency_ms,
                    validation_passed=False,
                    fallback_used=False,
                    input_kind=parsed.kind,
                    status="validation_error",
                    error_code=type(exc).__name__,
                )
                raise SchemaValidationError(f"AI 返回 SO 草案未通过 Schema 校验：{exc}") from exc
            fallback_used = True
            draft = _fallback_parse_so(parsed, master)

        latency_ms = int((time.perf_counter() - start) * 1000)
        self.audit_logger.record(
            endpoint="/api/v1/conversions/so/draft",
            provider=provider.provider_name,
            model=provider.model_name,
            latency_ms=latency_ms,
            validation_passed=validation_passed,
            fallback_used=fallback_used,
            input_kind=parsed.kind,
            status="ok" if validation_passed else "fallback",
        )
        self.drafts.issue(draft.draft_id, "so", auth_header)
        return SOConvertResponse(
            draft=draft,
            meta=ConversionMeta(
                provider=provider.provider_name,
                model=provider.model_name,
                is_local=provider.is_local,
                latency_ms=latency_ms,
                validation_passed=validation_passed,
                fallback_used=fallback_used,
                privacy_notice=_build_privacy_notice(provider),
            ),
            source_summary=parsed.source_summary,
        )

    def confirm_sales_order(
        self,
        req: SOConfirmRequest,
        *,
        auth_header: str | None = None,
    ) -> SOConfirmResponse:
        start = time.perf_counter()
        body = req.model_dump(exclude={"draft_id"}, exclude_none=True)

        def write(target: dict[str, Any]) -> dict[str, Any]:
            return self.erp_adapter.confirm_draft(req.draft_id, "so", body, auth_header=auth_header)

        result = self.drafts.confirm(req.draft_id, "so", auth_header, body, write)
        self.audit_logger.record(
            endpoint="/api/v1/conversions/so/confirm",
            provider="erp_write",
            model="erpnext_rest",
            latency_ms=int((time.perf_counter() - start) * 1000),
            validation_passed=True,
            fallback_used=False,
            confirmed_write=True,
            input_kind="confirm",
        )
        return SOConfirmResponse.model_validate(result)

    def draft_bom(
        self,
        req: BOMConvertRequest,
        *,
        auth_header: str | None = None,
    ) -> BOMConvertResponse:
        start = time.perf_counter()
        provider = self.llm_router.resolve(req.provider_mode)
        tracker_detail: dict[str, Any] = {}
        if req.tracker_name:
            tracker_detail = self.erp_adapter.get_tracker_detail(
                req.tracker_name, auth_header=auth_header
            )

        finished_code = req.finished_item_code.strip() or str(tracker_detail.get("item_code") or "")
        if req.tracker_name and finished_code != tracker_detail.get("item_code"):
            raise ERPAdapterError(409, "追踪行与成品不一致，请重新选择")
        finished_name = str(tracker_detail.get("item_name") or "")
        rag_query = " ".join(
            part for part in (finished_code, finished_name, req.process_description) if part
        )
        citations = self.knowledge_retriever.search(rag_query, top_k=req.top_k)
        valid_source_ids = {hit.source_id for hit in citations}

        master = self.erp_adapter.get_master_data(auth_header=auth_header)
        known_items = {it["item_code"]: it for it in master.items}

        rag_context = (
            "\n".join(
                f"[{hit.source_id}]（{hit.category}｜{hit.title}｜相关度 {hit.score:.2f}）\n"
                f"{hit.snippet}"
                for hit in citations
            )
            or "（当前工程知识库暂无匹配片段）"
        )

        system_prompt = (
            "你是五金制造结构工程助手。请依据工艺描述、成品信息与工程知识库检索片段，"
            "生成物料清单（BOM）草案。\n"
            "必须严格返回单个 JSON 对象：\n"
            '{"finished_item_code": "成品编码", "items": [{"item_code": "子物料编码", '
            '"item_name": "子物料名称", "qty": 正数单耗, "uom": "Nos", '
            '"source_citation": "引用的KB-xxx编号或空字符串", "rationale": "用量与选型依据"}], '
            '"engineering_notes": "综合工程规范与防驳回建议", "missing_fields": []}\n'
            f"已知 ERP 子物料参考：{', '.join(list(known_items.keys())[:40]) or '无'}\n"
            "仅允许引用下方提供的真实知识片段编号（如 KB-xxxx-C1），"
            "严禁虚构引用编号；qty 必须 > 0。"
        )
        user_prompt = (
            f"目标销售订单行追踪：{req.tracker_name or '未绑定'}\n"
            f"目标成品编码：{finished_code or '未指定'}（{finished_name or '未知品名'}）\n"
            f"工艺描述：\n{req.process_description}\n\n"
            f"检索到的工程知识库参考片段：\n{rag_context}"
        )

        validation_passed = True
        fallback_used = False
        draft: BOMDraft

        try:
            resp = provider.complete(
                [
                    LLMMessage(role="system", content=system_prompt),
                    LLMMessage(role="user", content=user_prompt),
                ],
                options=LLMRequestOptions(temperature=0.1, json_mode=True),
            )
            payload_dict = json.loads(_strip_code_fences(resp.content))
            validated = _LLMBOMDraftPayload.model_validate(payload_dict)

            warnings: list[str] = []
            stripped_citations: list[str] = []
            lines: list[BOMDraftLine] = []
            for row in validated.items:
                code = row.item_code.strip()
                erp_info = known_items.get(code, {})
                citation = row.source_citation.strip()
                if citation and citation not in valid_source_ids:
                    stripped_citations.append(citation)
                    citation = ""
                lines.append(
                    BOMDraftLine(
                        item_code=code,
                        item_name=row.item_name.strip() or erp_info.get("item_name", ""),
                        qty=row.qty,
                        uom=row.uom.strip() or erp_info.get("uom", "Nos"),
                        matched_in_erp=code in known_items,
                        source_citation=citation,
                        rationale=row.rationale.strip(),
                    )
                )

            if stripped_citations:
                warnings.append(
                    f"已拦截并清空不存在的知识库引用标识：{', '.join(stripped_citations)}"
                )
            unmatched = [line.item_code for line in lines if not line.matched_in_erp]
            if unmatched:
                warnings.append(f"以下子物料编码暂未匹配 ERPNext 主数据：{', '.join(unmatched)}")

            draft = BOMDraft(
                tracker_name=req.tracker_name or "",
                finished_item_code=finished_code or validated.finished_item_code.strip(),
                items=lines,
                engineering_notes=validated.engineering_notes.strip(),
                missing_fields=list(validated.missing_fields),
                warnings=warnings,
            )
        except (LLMError, json.JSONDecodeError, ValidationError, ValueError) as exc:
            validation_passed = False
            if not req.allow_fallback:
                self.audit_logger.record(
                    endpoint="/api/v1/conversions/bom/draft",
                    provider=provider.provider_name,
                    model=provider.model_name,
                    latency_ms=int((time.perf_counter() - start) * 1000),
                    validation_passed=False,
                    fallback_used=False,
                    rag_hit_count=len(citations),
                    input_kind="bom_rag",
                    status="validation_error",
                    error_code=type(exc).__name__,
                )
                raise SchemaValidationError(f"AI 返回 BOM 草案未通过 Schema 校验：{exc}") from exc
            fallback_used = True
            draft = _fallback_parse_bom(req, citations, master, finished_code)

        latency_ms = int((time.perf_counter() - start) * 1000)
        self.audit_logger.record(
            endpoint="/api/v1/conversions/bom/draft",
            provider=provider.provider_name,
            model=provider.model_name,
            latency_ms=latency_ms,
            validation_passed=validation_passed,
            fallback_used=fallback_used,
            rag_hit_count=len(citations),
            input_kind="bom_rag",
            status="ok" if validation_passed else "fallback",
        )
        self.drafts.issue(
            draft.draft_id,
            "bom",
            auth_header,
            tracker_name=draft.tracker_name,
            finished_item_code=draft.finished_item_code,
        )
        return BOMConvertResponse(
            draft=draft,
            rag_citations=citations,
            meta=ConversionMeta(
                provider=provider.provider_name,
                model=provider.model_name,
                is_local=provider.is_local,
                latency_ms=latency_ms,
                validation_passed=validation_passed,
                fallback_used=fallback_used,
                privacy_notice=_build_privacy_notice(provider),
            ),
        )

    def confirm_bom(
        self,
        req: BOMConfirmRequest,
        *,
        auth_header: str | None = None,
    ) -> BOMConfirmResponse:
        start = time.perf_counter()
        body = req.model_dump(exclude={"draft_id"}, exclude_none=True)

        def write(target: dict[str, Any]) -> dict[str, Any]:
            current = self.erp_adapter.get_tracker_detail(req.tracker_name, auth_header=auth_header)
            if current.get("item_code") != req.finished_item_code:
                raise ERPAdapterError(409, "成品已改变，请重新生成 BOM 草案")
            return self.erp_adapter.confirm_draft(
                req.draft_id, "bom", body, auth_header=auth_header
            )

        result = self.drafts.confirm(req.draft_id, "bom", auth_header, body, write)
        self.audit_logger.record(
            endpoint="/api/v1/conversions/bom/confirm",
            provider="erp_write",
            model="erpnext_rest",
            latency_ms=int((time.perf_counter() - start) * 1000),
            validation_passed=True,
            fallback_used=False,
            confirmed_write=True,
            input_kind="confirm",
        )
        return BOMConfirmResponse.model_validate(result)

    def draft_pricing(
        self,
        tracker_name: str,
        parsed: ParsedSourceInput,
        *,
        provider_mode: RequestedProviderMode = "default",
        allow_fallback: bool = True,
        auth_header: str | None = None,
    ) -> PricingConvertResponse:
        start = time.perf_counter()
        provider = self.llm_router.resolve(provider_mode)

        workbench = self.erp_adapter.get_pr_pricing_workbench(tracker_name, auth_header=auth_header)
        master = self.erp_adapter.get_master_data(auth_header=auth_header)
        known_suppliers = set(master.suppliers)

        mr_name = str(workbench.get("material_request") or "")
        pr_rows_raw = workbench.get("items") or []
        pr_items_by_code: dict[str, dict[str, Any]] = {
            str(row.get("item_code") or ""): dict(row)
            for row in pr_rows_raw
            if isinstance(row, dict) and row.get("item_code")
        }

        pr_summary = (
            "\n".join(
                f"- {code}（{row.get('item_name', '')}），缺口数量 "
                f"{row.get('qty')} {row.get('uom', 'Nos')}"
                for code, row in pr_items_by_code.items()
            )
            or "（当前追踪行尚无 PR 缺口物料）"
        )

        system_prompt = (
            "你是五金制造开发采购助手。请从供应商非结构化报价文本或表格中提取单价录入草案。\n"
            "必须严格返回单个 JSON 对象：\n"
            '{"items": [{"item_code": "物料编码", "supplier": "供应商名称", '
            '"unit_price": 正数单价, "currency": "原报价三位币种代码，未注明留空，不换算", '
            '"notes": "交期或含税备注"}], '
            '"missing_fields": []}\n'
            f"当前 PR 缺口物料：\n{pr_summary}\n"
            f"ERP 已知供应商：{', '.join(master.suppliers[:30]) or '无'}\n"
            "unit_price 必须为大于 0 的数字；严禁篡改或编造未在报价中出现的价格。"
        )

        validation_passed = True
        fallback_used = False
        raw_lines: list[PricingDraftLine] = []
        missing_fields: list[str] = []
        warnings: list[str] = []

        try:
            resp = provider.complete(
                [
                    LLMMessage(role="system", content=system_prompt),
                    LLMMessage(role="user", content=parsed.raw_text),
                ],
                options=LLMRequestOptions(temperature=0.0, json_mode=True),
            )
            payload_dict = json.loads(_strip_code_fences(resp.content))
            validated = _LLMPricingDraftPayload.model_validate(payload_dict)
            missing_fields = list(validated.missing_fields)
            for row in validated.items:
                raw_lines.append(
                    PricingDraftLine(
                        item_code=row.item_code.strip(),
                        supplier=row.supplier.strip(),
                        unit_price=row.unit_price,
                        currency=row.currency.strip().upper(),
                        notes=row.notes.strip(),
                    )
                )
        except (LLMError, json.JSONDecodeError, ValidationError, ValueError) as exc:
            validation_passed = False
            if not allow_fallback:
                self.audit_logger.record(
                    endpoint="/api/v1/conversions/pricing/draft",
                    provider=provider.provider_name,
                    model=provider.model_name,
                    latency_ms=int((time.perf_counter() - start) * 1000),
                    validation_passed=False,
                    fallback_used=False,
                    input_kind=parsed.kind,
                    status="validation_error",
                    error_code=type(exc).__name__,
                )
                raise SchemaValidationError(f"AI 返回单价草案未通过 Schema 校验：{exc}") from exc
            fallback_used = True
            fb = _fallback_parse_pricing(tracker_name, mr_name, parsed, pr_items_by_code)
            raw_lines = fb.items
            missing_fields = fb.missing_fields
            warnings = fb.warnings

        # Never let model output relabel a structured quote. Conflicting
        # currencies for the same code require clarification before confirmation.
        source_codes: dict[str, set[str]] = {}
        for source_row in parsed.table_rows or []:
            code = _pick_row_value(source_row, ("item_code", "物料编码", "料号", "sku"))
            currency = _pick_row_value(source_row, ("currency", "币种")).strip().upper()
            if code:
                source_codes.setdefault(code, set()).add(_quote_currency(currency))
        target_currency = str(workbench.get("currency") or "").strip().upper()
        enriched_lines: list[PricingDraftLine] = []
        matched_pr_codes: set[str] = set()
        for line in raw_lines:
            if line.item_code in source_codes:
                currencies = source_codes[line.item_code]
                line.currency = next(iter(currencies)) if len(currencies) == 1 else ""
            else:
                line.currency = (
                    "" if parsed.table_rows else _source_currency(parsed.raw_text, line.item_code)
                )
            pr_row = pr_items_by_code.get(line.item_code)
            matched_pr = pr_row is not None
            if matched_pr:
                matched_pr_codes.add(line.item_code)
            hist_refs = (
                list(pr_row.get("historical_prices") or [])
                if pr_row and isinstance(pr_row.get("historical_prices"), list)
                else []
            )
            if not line.currency or line.currency != target_currency:
                warnings.append(
                    f"{line.item_code} 报价币种 {line.currency or '未知'} 与 ERP 采购币种 "
                    f"{target_currency or '未知'} 不匹配，请核实并重新报价，禁止直接写入。"
                )
            hist_refs = [
                r for r in hist_refs if line.currency and r.get("currency") == line.currency
            ]
            latest, avg, dev_pct, dev_level, dev_note = _compute_price_deviation(
                line.unit_price, hist_refs
            )
            supplier_matched = bool(line.supplier and line.supplier in known_suppliers)
            if line.supplier and not supplier_matched:
                warnings.append(f"供应商「{line.supplier}」暂未匹配 ERPNext 主数据，请人工核对。")
            if not matched_pr:
                warnings.append(f"物料「{line.item_code}」不在当前 PR 缺口清单中，请核对或删除。")

            enriched_lines.append(
                PricingDraftLine(
                    material_request_item=str(pr_row.get("material_request_item") or "")
                    if pr_row
                    else "",
                    item_code=line.item_code,
                    item_name=str(pr_row.get("item_name") or "") if pr_row else "",
                    pr_qty=float(pr_row.get("qty") or 0) if pr_row else 0.0,
                    uom=str(pr_row.get("uom") or "Nos") if pr_row else "Nos",
                    supplier=line.supplier,
                    supplier_matched_in_erp=supplier_matched,
                    unit_price=line.unit_price,
                    currency=line.currency,
                    matched_pr_line=matched_pr,
                    historical_latest_price=latest,
                    historical_avg_price=avg,
                    deviation_pct=dev_pct,
                    deviation_level=dev_level,
                    deviation_note=dev_note,
                    notes=line.notes,
                )
            )

        unmatched_pr_items = [c for c in pr_items_by_code if c not in matched_pr_codes]
        if any(not line.supplier for line in enriched_lines) and "供应商" not in "".join(
            missing_fields
        ):
            missing_fields.append("部分物料缺少指定供应商（supplier）")

        draft = PricingDraft(
            tracker_name=tracker_name,
            material_request=mr_name,
            items=enriched_lines,
            target_currency=target_currency,
            unmatched_pr_items=unmatched_pr_items,
            missing_fields=missing_fields,
            warnings=list(dict.fromkeys(warnings)),
        )
        latency_ms = int((time.perf_counter() - start) * 1000)
        self.audit_logger.record(
            endpoint="/api/v1/conversions/pricing/draft",
            provider=provider.provider_name,
            model=provider.model_name,
            latency_ms=latency_ms,
            validation_passed=validation_passed,
            fallback_used=fallback_used,
            input_kind=parsed.kind,
            status="ok" if validation_passed else "fallback",
        )
        self.drafts.issue(
            draft.draft_id,
            "pricing",
            auth_header,
            tracker_name=tracker_name,
            material_request=mr_name,
            finished=workbench.get("item_code"),
            currencies={line.item_code: line.currency for line in enriched_lines},
            request_items={line.item_code: line.material_request_item for line in enriched_lines},
        )
        return PricingConvertResponse(
            draft=draft,
            meta=ConversionMeta(
                provider=provider.provider_name,
                model=provider.model_name,
                is_local=provider.is_local,
                latency_ms=latency_ms,
                validation_passed=validation_passed,
                fallback_used=fallback_used,
                privacy_notice=_build_privacy_notice(provider),
            ),
            source_summary=parsed.source_summary,
        )

    def confirm_pricing(
        self,
        req: PricingConfirmRequest,
        *,
        auth_header: str | None = None,
    ) -> PricingConfirmResponse:
        start = time.perf_counter()
        body = req.model_dump(exclude={"draft_id"}, exclude_none=True)

        def write(target: dict[str, Any]) -> dict[str, Any]:
            wb = self.erp_adapter.get_pr_pricing_workbench(
                req.tracker_name, auth_header=auth_header
            )
            if (
                not target["material_request"]
                or wb.get("material_request") != target["material_request"]
                or wb.get("item_code") != target["finished"]
            ):
                raise ERPAdapterError(409, "请购单或成品已改变，请重新生成报价草案")
            current_items = {r["item_code"]: r["material_request_item"] for r in wb["items"]}
            for line in req.items:
                expected = target["request_items"].get(line.item_code)
                if (
                    not expected
                    or current_items.get(line.item_code) != expected
                    or (line.material_request_item and line.material_request_item != expected)
                ):
                    raise ERPAdapterError(409, "请购物料行已改变，请重新生成报价草案")
                if (
                    line.currency != wb.get("currency")
                    or target["currencies"].get(line.item_code) != line.currency
                ):
                    raise SchemaValidationError(
                        "报价原币种必须明确且与 ERP 采购币种一致，请重新核价"
                    )
            body["material_request"] = target["material_request"]
            body["finished_item_code"] = target["finished"]
            return self.erp_adapter.confirm_draft(
                req.draft_id, "pricing", body, auth_header=auth_header
            )

        result = self.drafts.confirm(req.draft_id, "pricing", auth_header, body, write)
        self.audit_logger.record(
            endpoint="/api/v1/conversions/pricing/confirm",
            provider="erp_write",
            model="erpnext_rest",
            latency_ms=int((time.perf_counter() - start) * 1000),
            validation_passed=True,
            fallback_used=False,
            confirmed_write=True,
            input_kind="confirm",
        )
        return PricingConfirmResponse.model_validate(result)
