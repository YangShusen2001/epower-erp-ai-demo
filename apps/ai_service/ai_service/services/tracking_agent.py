from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from ai_service.interfaces.erp import ERPAdapter, ERPAdapterError
from ai_service.interfaces.knowledge import KnowledgeChunkHit, KnowledgeRetriever
from ai_service.interfaces.llm import (
    LLMError,
    LLMMessage,
    LLMProvider,
    LLMProviderRouter,
    LLMRequestOptions,
    RequestedProviderMode,
)
from ai_service.interfaces.tools import (
    ToolCallTrace,
    ToolExecutionError,
    ToolRegistry,
    build_default_tool_registry,
    strip_sensitive_tool_fields,
)
from ai_service.schemas.common import PrivacyNotice
from ai_service.schemas.tracking import (
    CopyableReminderDraft,
    DeferredOrderItem,
    ERPFactRecord,
    RecommendedOrderItem,
    TrackingAIAnalysis,
    TrackingAnalysisResponse,
    TrackingMeta,
)
from ai_service.services.audit import AuditLogger

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_REF_ALIAS_RE = re.compile(r"(?:item|ord)[-_ ]?0*(\d+)", re.IGNORECASE)
_ANY_REF_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])(?:ITEM|ORD)[-_ ]?\d+(?![0-9])", re.IGNORECASE)
_COMPLETED_STAGES: frozenset[str] = frozenset({"采购完成", "齐料完成", "已取消"})
_NEGATION_ACTION_MARKERS: tuple[str, ...] = (
    "不要优先",
    "暂缓处理",
    "暂缓跟进",
    "无需催办",
    "暂不催办",
    "不建议优先",
    "不必跟进",
)
_RAG_TRIGGER_KEYWORDS: tuple[str, ...] = (
    "bom",
    "物料清单",
    "驳回",
    "退回",
    "sop",
    "规范",
    "工艺",
    "原因",
    "为什么",
    "诊断",
    "根因",
    "防松",
    "螺母",
    "垫片",
    "不锈钢",
    "缺价",
    "单价",
    "加急",
    "紧急",
    "门锁",
    "合页",
    "支架",
    "滑轨",
    "拉手",
)


class _LLMRecommendedItem(BaseModel):
    ref_id: str = Field(min_length=1)
    priority_rank: int = Field(default=1, ge=1)
    root_cause: str = ""
    recommended_action: str = ""
    rag_source_ids: list[str] = Field(default_factory=list)


class _LLMDeferredItem(BaseModel):
    ref_id: str = Field(min_length=1)
    defer_reason: str = ""


class _LLMReminderDraft(BaseModel):
    ref_id: str = Field(min_length=1)
    target_role: str = ""
    subject: str = ""
    message: str = ""


class _LLMTrackingOutput(BaseModel):
    summary: str = Field(min_length=1)
    recommended_items: list[_LLMRecommendedItem] = Field(default_factory=list)
    deferred_items: list[_LLMDeferredItem] = Field(default_factory=list)
    reminder_drafts: list[_LLMReminderDraft] = Field(default_factory=list)


def _parse_date(raw: Any) -> date | None:
    if not raw:
        return None
    text = str(raw).strip()[:10]
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _parse_datetime(raw: Any) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        try:
            dt = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
            return dt.replace(tzinfo=UTC)
        except ValueError:
            return None


def _classify_blocker(row: dict[str, Any]) -> str:
    stage = str(row.get("current_stage") or "")
    reason = str(row.get("blocking_reason") or "")
    bom_status = str(row.get("bom_review_status") or "")
    pricing_status = str(row.get("pricing_status") or "")
    if stage in _COMPLETED_STAGES:
        return "已完结"
    if "驳回" in reason or bom_status == "已驳回":
        return "BOM驳回待修订"
    if "退回" in reason or row.get("material_release_status") == "已退回":
        return "物料放行退回补确认"
    if (
        "单价" in reason
        or "供应商" in reason
        or stage == "待单价录入"
        or pricing_status in ("待录入", "部分录价")
    ):
        return "缺价或缺失供应商"
    if stage == "并行研发确认":
        return "并行研发确认等待"
    if stage == "待物料放行":
        return "待物料放行"
    if stage == "待BOM起草与审核":
        return "BOM待起草或待审核"
    if stage == "待采购请购":
        return "待核算净缺口生成PR"
    if stage == "待执行采购":
        return "待拆单执行PO"
    return "正常流转等待"


def _strip_json_fences(raw: str) -> str:
    cleaned = _CODE_FENCE_RE.sub("", raw.strip()).strip()
    if cleaned.startswith("{") and cleaned.endswith("}"):
        return cleaned
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def _normalize_llm_payload(raw_data: Any) -> dict[str, Any]:
    if not isinstance(raw_data, dict):
        raise ValueError("模型返回顶层结构必须是 JSON 对象")
    data = dict(raw_data)
    if "recommended_items" not in data and "recommended" in data:
        data["recommended_items"] = data.pop("recommended")
    if "deferred_items" not in data and "deferred" in data:
        data["deferred_items"] = data.pop("deferred")
    if "reminder_drafts" not in data and "drafts" in data:
        data["reminder_drafts"] = data.pop("drafts")
    if not str(data.get("summary") or "").strip():
        data["summary"] = "已完成只读队列分析。"
    return data


class TrackingAnonymizer:
    """Session-scoped anonymizer ensuring zero PII, real IDs, or prices reach external LLMs."""

    def __init__(
        self,
        *,
        trackers: list[dict[str, Any]],
        erp_adapter: ERPAdapter,
        now: datetime,
        auth_header: str | None = None,
    ) -> None:
        self._erp = erp_adapter
        self._now = now
        self._auth = auth_header

        sorted_trackers = sorted(
            trackers,
            key=lambda r: (
                str(r.get("delivery_date") or "9999-12-31"),
                str(r.get("sales_order") or ""),
                str(r.get("name") or ""),
            ),
        )
        self.ref_to_row: dict[str, dict[str, Any]] = {}
        self.tracker_to_ref: dict[str, str] = {}
        self.so_to_order_group: dict[str, str] = {}
        self.order_group_to_refs: dict[str, list[str]] = {}

        for idx, row in enumerate(sorted_trackers, start=1):
            ref_id = f"ITEM-{idx:03d}"
            t_name = str(row.get("name") or "")
            so_name = str(row.get("sales_order") or "")
            if so_name and so_name not in self.so_to_order_group:
                ord_id = f"ORD-{len(self.so_to_order_group) + 1:03d}"
                self.so_to_order_group[so_name] = ord_id
            ord_group = self.so_to_order_group.get(so_name, f"ORD-{idx:03d}")

            self.ref_to_row[ref_id] = dict(row)
            if t_name:
                self.tracker_to_ref[t_name] = ref_id
            self.order_group_to_refs.setdefault(ord_group, []).append(ref_id)

        self._detail_cache: dict[str, dict[str, Any]] = {}
        self._proc_cache: dict[str, dict[str, Any]] = {}
        self._shortage_cache: dict[str, dict[str, Any]] = {}
        self._bom_diff_cache: dict[str, dict[str, Any]] = {}
        self._reminder_cache: dict[str, dict[str, Any]] = {}

    def _get_detail(self, tracker_name: str, auth_header: str | None = None) -> dict[str, Any]:
        if tracker_name not in self._detail_cache:
            try:
                self._detail_cache[tracker_name] = self._erp.get_tracker_detail(
                    tracker_name, auth_header=auth_header or self._auth
                )
            except ERPAdapterError:
                self._detail_cache[tracker_name] = dict(
                    self.ref_to_row.get(self.tracker_to_ref.get(tracker_name, ""), {})
                )
        return self._detail_cache[tracker_name]

    def _get_procurement(self, tracker_name: str, auth_header: str | None = None) -> dict[str, Any]:
        if tracker_name not in self._proc_cache:
            try:
                self._proc_cache[tracker_name] = self._erp.get_procurement_detail(
                    tracker_name, auth_header=auth_header or self._auth
                )
            except ERPAdapterError:
                self._proc_cache[tracker_name] = {}
        return self._proc_cache[tracker_name]

    def _get_shortage(self, tracker_name: str, auth_header: str | None = None) -> dict[str, Any]:
        if tracker_name not in self._shortage_cache:
            try:
                self._shortage_cache[tracker_name] = self._erp.preview_net_shortage(
                    tracker_name, auth_header=auth_header or self._auth
                )
            except ERPAdapterError:
                self._shortage_cache[tracker_name] = {}
        return self._shortage_cache[tracker_name]

    def _get_reminders(self, tracker_name: str, auth_header: str | None = None) -> dict[str, Any]:
        if tracker_name not in self._reminder_cache:
            try:
                self._reminder_cache[tracker_name] = self._erp.get_reminder_status(
                    tracker_name, auth_header=auth_header or self._auth
                )
            except ERPAdapterError:
                self._reminder_cache[tracker_name] = {
                    "tracker": tracker_name,
                    "timers": [],
                    "logs": [],
                }
        return self._reminder_cache[tracker_name]

    def resolve_ref_id(self, raw_ref: str) -> str | None:
        cleaned = raw_ref.strip().strip("[](){}\"'`")
        if not cleaned:
            return None
        upper = cleaned.upper()
        if upper in self.ref_to_row:
            return upper
        m = _REF_ALIAS_RE.fullmatch(cleaned)
        if m:
            num = int(m.group(1))
            if cleaned.lower().startswith("ord"):
                ord_key = f"ORD-{num:03d}"
                refs = self.order_group_to_refs.get(ord_key, [])
                return refs[0] if len(refs) == 1 else None
            candidate = f"ITEM-{num:03d}"
            if candidate in self.ref_to_row:
                return candidate
        return None

    def _collect_sensitive_literals(self) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        for ref_id, row in self.ref_to_row.items():
            t_name = str(row.get("name") or "")
            so_name = str(row.get("sales_order") or "")
            ord_id = self.so_to_order_group.get(so_name, "")
            if t_name:
                pairs.append((t_name, ref_id))
            if so_name:
                pairs.append((so_name, ord_id or ref_id))
            for field in (
                "customer",
                "item_name",
                "active_bom",
                "material_request",
                "spec_confirmed_by",
                "sample_confirmed_by",
                "material_released_by",
            ):
                val = str(row.get(field) or "").strip()
                if val and len(val) >= 2:
                    pairs.append((val, f"[已脱敏-{ref_id}]"))
            for po in str(row.get("linked_purchase_orders") or "").split(","):
                po_clean = po.strip()
                if po_clean:
                    pairs.append((po_clean, "[已脱敏PO]"))
            for hist in row.get("history") or []:
                actor = str(hist.get("actor") or "").strip()
                if actor and len(actor) >= 2:
                    pairs.append((actor, "[已脱敏人员]"))
            for log in row.get("bom_review_logs") or []:
                actor = str(log.get("actor") or "").strip()
                if actor and len(actor) >= 2:
                    pairs.append((actor, "[已脱敏人员]"))
        pairs.sort(key=lambda pair: len(pair[0]), reverse=True)
        return pairs

    def scrub_text(self, text: str) -> str:
        scrubbed = _EMAIL_RE.sub("[已脱敏人员]", text)
        for literal, replacement in self._collect_sensitive_literals():
            if literal in scrubbed:
                scrubbed = scrubbed.replace(literal, replacement)
        return scrubbed

    def deanonymize_text(self, text: str) -> str:
        result = text
        # Replace ITEM aliases cleanly (longest / exact first)
        for ref_id, row in self.ref_to_row.items():
            t_name = str(row.get("name") or "")
            so_name = str(row.get("sales_order") or "")
            item_name = str(row.get("item_name") or row.get("item_code") or "")
            label = f"{so_name} / {t_name}（{item_name}）"
            num = int(ref_id.split("-")[1])
            pattern = re.compile(rf"(?<![A-Za-z0-9])ITEM[-_ ]?0*{num}(?![0-9])", re.IGNORECASE)
            result = pattern.sub(label, result)
        for so_name, ord_id in self.so_to_order_group.items():
            num = int(ord_id.split("-")[1])
            pattern = re.compile(rf"(?<![A-Za-z0-9])ORD[-_ ]?0*{num}(?![0-9])", re.IGNORECASE)
            result = pattern.sub(so_name, result)
        return result

    def _days_until(self, raw_date: Any) -> int | None:
        parsed = _parse_date(raw_date)
        if parsed is None:
            return None
        return (parsed - self._now.date()).days

    def _waiting_minutes(
        self, row: dict[str, Any], reminder_data: dict[str, Any] | None = None
    ) -> int:
        timers = (reminder_data or {}).get("timers") or []
        active_timer = next((t for t in timers if int(t.get("is_active") or 0) == 1), None)
        entered_raw = (
            active_timer.get("entered_at")
            if active_timer is not None
            else row.get("stage_entered_at")
        )
        entered_dt = _parse_datetime(entered_raw)
        if entered_dt is None:
            return 0
        return max(0, int((self._now - entered_dt).total_seconds() // 60))

    def _is_escalated(self, reminder_data: dict[str, Any] | None) -> bool:
        timers = (reminder_data or {}).get("timers") or []
        return any(int(t.get("is_escalated") or 0) == 1 for t in timers)

    def _build_queue_item(
        self,
        *,
        ref_id: str,
        row: dict[str, Any],
        rem: dict[str, Any] | None,
        days_del: int | None,
        days_req: int | None,
    ) -> dict[str, Any]:
        so_name = str(row.get("sales_order") or "")
        return {
            "ref_id": ref_id,
            "order_group": self.so_to_order_group.get(so_name, "ORD-000"),
            "stage_label": str(row.get("current_stage") or ""),
            "owner_role_label": str(row.get("current_owner_roles") or ""),
            "waiting_minutes": self._waiting_minutes(row, rem),
            "days_to_delivery": days_del,
            "days_to_required_date": days_req,
            "blocker_category": _classify_blocker(row),
            "is_blocked": bool(str(row.get("blocking_reason") or "").strip()),
            "bom_status": str(row.get("bom_review_status") or "未开始"),
            "pricing_status": str(row.get("pricing_status") or "未开始"),
            "is_escalated": self._is_escalated(rem),
        }

    def build_queue_summary_for_llm(self) -> list[dict[str, Any]]:
        summary: list[dict[str, Any]] = []
        for ref_id, row in self.ref_to_row.items():
            t_name = str(row.get("name") or "")
            rem = self._reminder_cache.get(t_name)
            proc = self._proc_cache.get(t_name)
            req_date = (
                (proc or {}).get("schedule_date")
                or row.get("required_date")
                or row.get("delivery_date")
            )
            summary.append(
                self._build_queue_item(
                    ref_id=ref_id,
                    row=row,
                    rem=rem,
                    days_del=self._days_until(row.get("delivery_date")),
                    days_req=self._days_until(req_date),
                )
            )
        return summary

    def _require_ref_tracker(self, ref_id: str) -> tuple[str, str]:
        resolved = self.resolve_ref_id(ref_id)
        if resolved is None:
            raise ValueError(f"未找到匿名编号 {ref_id} 对应的会话订单行")
        row = self.ref_to_row[resolved]
        return resolved, str(row.get("name") or "")

    # ---- TrackingToolContext implementation (strictly anonymized & price-free) ----

    def tool_get_active_tracking_queue(
        self,
        *,
        stage: str | None = None,
        only_blocked: bool = False,
        urgency_days_max: int | None = None,
        include_completed: bool = False,
    ) -> dict[str, Any]:
        # Pre-warm reminders/procurement for active rows so days_to_required_date is accurate
        items: list[dict[str, Any]] = []
        for ref_id, row in self.ref_to_row.items():
            row_stage = str(row.get("current_stage") or "")
            if not include_completed and row_stage in _COMPLETED_STAGES:
                continue
            if stage and row_stage != stage:
                continue
            is_blocked = bool(str(row.get("blocking_reason") or "").strip())
            if only_blocked and not is_blocked:
                continue
            t_name = str(row.get("name") or "")
            rem = self._get_reminders(t_name) if t_name else {}
            proc = self._get_procurement(t_name) if row.get("material_request") else {}
            req_date = proc.get("schedule_date") or row.get("delivery_date")
            days_req = self._days_until(req_date)
            days_del = self._days_until(row.get("delivery_date"))
            effective_days = days_req if days_req is not None else days_del
            if urgency_days_max is not None and effective_days is not None:
                if effective_days > urgency_days_max:
                    continue
            items.append(
                self._build_queue_item(
                    ref_id=ref_id,
                    row=row,
                    rem=rem,
                    days_del=days_del,
                    days_req=days_req,
                )
            )
        return {"count": len(items), "items": items}

    def tool_get_so_line_detail(
        self,
        ref_id: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        resolved, t_name = self._require_ref_tracker(ref_id)
        detail = self._get_detail(t_name, auth_header=auth_header)
        rem = self._get_reminders(t_name, auth_header=auth_header)
        parallel = detail.get("parallel_confirmations") or {}
        spec = parallel.get("spec") or {}
        sample = parallel.get("sample") or {}
        release = detail.get("material_release") or {}
        linked = detail.get("linked_documents") or {}
        so_name = str(detail.get("sales_order") or "")
        return dict(
            strip_sensitive_tool_fields(
                {
                    "ref_id": resolved,
                    "order_group": self.so_to_order_group.get(so_name, "ORD-000"),
                    "stage_label": str(detail.get("current_stage") or ""),
                    "owner_role_label": str(detail.get("current_owner_roles") or ""),
                    "blocker_category": _classify_blocker(detail),
                    "blocking_reason_summary": self.scrub_text(
                        str(detail.get("blocking_reason") or "")
                    ),
                    "waiting_minutes": self._waiting_minutes(detail, rem),
                    "days_to_delivery": self._days_until(detail.get("delivery_date")),
                    "spec_confirm_status": str(
                        spec.get("status") or detail.get("spec_confirm_status") or ""
                    ),
                    "sample_confirm_status": str(
                        sample.get("status") or detail.get("sample_confirm_status") or ""
                    ),
                    "material_release_status": str(
                        release.get("status") or detail.get("material_release_status") or ""
                    ),
                    "has_active_bom": bool(linked.get("bom") or detail.get("active_bom")),
                    "bom_review_status": str(detail.get("bom_review_status") or ""),
                    "has_material_request": bool(
                        linked.get("material_request") or detail.get("material_request")
                    ),
                    "pricing_status": str(detail.get("pricing_status") or ""),
                    "po_count": len(linked.get("purchase_orders") or []),
                    "attachment_count": len(detail.get("attachments") or []),
                }
            )
        )

    def tool_get_workflow_return_history(
        self,
        ref_id: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        resolved, t_name = self._require_ref_tracker(ref_id)
        detail = self._get_detail(t_name, auth_header=auth_header)
        history_rows = detail.get("history") or []
        bom_logs = detail.get("bom_review_logs") or []

        sanitized_history = [
            {
                "event_type": str(row.get("event_type") or ""),
                "from_stage": str(row.get("from_stage") or ""),
                "to_stage": str(row.get("to_stage") or ""),
                "actor_role": str(row.get("actor_role") or ""),
                "note": self.scrub_text(str(row.get("note") or "")),
            }
            for row in history_rows[-12:]
        ]
        sanitized_bom_logs = [
            {
                "revision_no": int(log.get("revision_no") or 1),
                "action": str(log.get("action") or ""),
                "reason_or_note": self.scrub_text(str(log.get("reason_or_note") or "")),
                "diff_summary": self.scrub_text(str(log.get("diff_summary") or "")),
            }
            for log in bom_logs[-8:]
        ]
        release_return_count = sum(
            1 for h in history_rows if "退回" in str(h.get("event_type") or "")
        )
        bom_reject_count = sum(1 for log in bom_logs if str(log.get("action") or "") == "驳回")
        return {
            "ref_id": resolved,
            "stage_label": str(detail.get("current_stage") or ""),
            "release_return_count": release_return_count,
            "bom_reject_count": bom_reject_count,
            "history": sanitized_history,
            "bom_review_logs": sanitized_bom_logs,
        }

    def tool_get_bom_version_diff(
        self,
        ref_id: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        resolved, t_name = self._require_ref_tracker(ref_id)
        detail = self._get_detail(t_name, auth_header=auth_header)
        bom_name = str(
            (detail.get("linked_documents") or {}).get("bom") or detail.get("active_bom") or ""
        )
        if not bom_name:
            return {"ref_id": resolved, "has_bom": False, "message": "当前行尚未关联 BOM"}
        if bom_name not in self._bom_diff_cache:
            try:
                self._bom_diff_cache[bom_name] = self._erp.get_bom_version_diff(
                    bom_name, auth_header=auth_header or self._auth
                )
            except ERPAdapterError as exc:
                return {"ref_id": resolved, "has_bom": False, "message": exc.message}
        diff = self._bom_diff_cache[bom_name]
        def _scrub_diff_rows(rows: Any) -> list[dict[str, Any]]:
            cleaned_rows: list[dict[str, Any]] = []
            for entry in rows or []:
                if not isinstance(entry, dict):
                    continue
                cleaned_rows.append(
                    {
                        k: v
                        for k, v in entry.items()
                        if k != "item_name"
                    }
                )
            return cleaned_rows

        return dict(
            strip_sensitive_tool_fields(
                {
                    "ref_id": resolved,
                    "has_bom": True,
                    "revision_no": int(diff.get("revision_no") or 1),
                    "review_status": str(diff.get("review_status") or ""),
                    "reject_reason": self.scrub_text(str(diff.get("reject_reason") or "")),
                    "revision_note": self.scrub_text(str(diff.get("revision_note") or "")),
                    "summary": self.scrub_text(str(diff.get("summary") or "")),
                    "added": _scrub_diff_rows(diff.get("added")),
                    "removed": _scrub_diff_rows(diff.get("removed")),
                    "changed": _scrub_diff_rows(diff.get("changed")),
                }
            )
        )

    def tool_get_net_shortage_and_pricing_status(
        self,
        ref_id: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        resolved, t_name = self._require_ref_tracker(ref_id)
        detail = self._get_detail(t_name, auth_header=auth_header)
        proc = self._get_procurement(t_name, auth_header=auth_header)
        shortage: dict[str, Any] = {}
        if detail.get("active_bom") or (detail.get("linked_documents") or {}).get("bom"):
            shortage = self._get_shortage(t_name, auth_header=auth_header)

        items_out: list[dict[str, Any]] = []
        for item in proc.get("items") or []:
            items_out.append(
                {
                    "item_code": str(item.get("item_code") or ""),
                    "uom": str(item.get("uom") or "Nos"),
                    "gross_qty": float(item.get("gross_qty") or 0.0),
                    "available_qty": float(item.get("available_qty") or 0.0),
                    "on_time_ordered_qty": float(item.get("on_time_ordered_qty") or 0.0),
                    "net_shortage_qty": float(item.get("qty") or 0.0),
                    "days_to_required_date": self._days_until(
                        item.get("schedule_date") or proc.get("schedule_date")
                    ),
                    "has_supplier": bool(str(item.get("designated_supplier") or "").strip()),
                    "is_priced": bool(item.get("is_priced")),
                }
            )
        if not items_out and shortage.get("shortage_lines"):
            for sl in shortage["shortage_lines"]:
                items_out.append(
                    {
                        "item_code": str(sl.get("item_code") or ""),
                        "uom": str(sl.get("uom") or "Nos"),
                        "gross_qty": float(sl.get("gross_qty") or 0.0),
                        "available_qty": float(sl.get("available_qty") or 0.0),
                        "on_time_ordered_qty": float(sl.get("on_time_ordered_qty") or 0.0),
                        "net_shortage_qty": float(sl.get("net_shortage") or 0.0),
                        "days_to_required_date": self._days_until(sl.get("required_date")),
                        "has_supplier": False,
                        "is_priced": False,
                    }
                )
        readiness = proc.get("readiness") or {}
        return {
            "ref_id": resolved,
            "has_material_request": bool(proc.get("material_request")),
            "pricing_status": str(proc.get("pricing_status") or detail.get("pricing_status") or ""),
            "is_ready": bool(readiness.get("is_ready", False)),
            "missing_price_count": int(readiness.get("missing_count") or 0),
            "blocking_reason": self.scrub_text(
                str(readiness.get("blocking_reason") or proc.get("blocking_reason") or "")
            ),
            "days_to_required_date": self._days_until(
                proc.get("schedule_date") or detail.get("delivery_date")
            ),
            "shortage_items": items_out,
        }

    def tool_get_reminder_records(
        self,
        ref_id: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        resolved, t_name = self._require_ref_tracker(ref_id)
        data = self._get_reminders(t_name, auth_header=auth_header)
        timers = data.get("timers") or []
        logs = data.get("logs") or []
        active_timer = next((t for t in timers if int(t.get("is_active") or 0) == 1), None)
        row = self.ref_to_row[resolved]
        return {
            "ref_id": resolved,
            "has_active_timer": active_timer is not None,
            "active_node_label": str((active_timer or {}).get("node_label") or ""),
            "active_owner_role": str((active_timer or {}).get("owner_role") or ""),
            "waiting_minutes": self._waiting_minutes(row, data),
            "remind_count": int((active_timer or {}).get("remind_count") or 0),
            "is_escalated": self._is_escalated(data),
            "recent_logs": [
                {
                    "log_type": str(log.get("log_type") or ""),
                    "channel": str(log.get("channel") or ""),
                    "delivery_status": str(log.get("delivery_status") or ""),
                    "summary": self.scrub_text(str(log.get("summary") or "")),
                }
                for log in logs[:6]
            ],
        }


class TrackingAgentService:
    """Read-only multi-tool tracking & single-order diagnosis agent with deterministic fallback."""

    def __init__(
        self,
        *,
        llm_router: LLMProviderRouter,
        erp_adapter: ERPAdapter,
        knowledge_retriever: KnowledgeRetriever,
        audit_logger: AuditLogger,
        max_rounds: int = 4,
        max_tool_calls: int = 8,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.llm_router = llm_router
        self.erp_adapter = erp_adapter
        self.knowledge_retriever = knowledge_retriever
        self.audit_logger = audit_logger
        self.max_rounds = max(1, max_rounds)
        self.max_tool_calls = max(1, max_tool_calls)
        self.now_fn = now_fn or (lambda: datetime.now(UTC))

    def _privacy_notice(self, provider: LLMProvider) -> PrivacyNotice:
        if provider.is_local:
            msg = (
                f"当前使用本地 Ollama（{provider.model_name}），智能跟单数据仅在本机/内网处理，"
                "且系统已启用临时编号脱敏与 ERP 实时核验。"
            )
        else:
            msg = (
                f"分级脱敏已启用：仅向外部模型 {provider.provider_name}（{provider.model_name}）"
                "发送脱敏临时编号（ITEM-xxx）、节点标签、等待分钟数与距交期天数；"
                "客户名称、真实单号、人员邮箱及采购单价绝不外发。可随时切换本地 Ollama。"
            )
        return PrivacyNotice(
            provider=provider.provider_name,
            model=provider.model_name,
            is_local=provider.is_local,
            message=msg,
            supports_ollama_switch=True,
        )

    def _should_trigger_rag(
        self,
        *,
        question: str,
        focus_ref: str | None,
        anonymizer: TrackingAnonymizer,
    ) -> bool:
        lowered = question.lower()
        if any(kw in lowered for kw in _RAG_TRIGGER_KEYWORDS):
            return True
        targets = [focus_ref] if focus_ref else list(anonymizer.ref_to_row.keys())
        for ref_id in targets:
            if not ref_id or ref_id not in anonymizer.ref_to_row:
                continue
            row = anonymizer.ref_to_row[ref_id]
            stage = str(row.get("current_stage") or "")
            if stage in ("并行研发确认", "待物料放行", "待BOM起草与审核", "待单价录入"):
                return True
            if str(row.get("bom_review_status") or "") == "已驳回":
                return True
            if str(row.get("blocking_reason") or "").strip():
                return True
        return False

    def _retrieve_knowledge_on_demand(
        self,
        *,
        question: str,
        focus_ref: str | None,
        anonymizer: TrackingAnonymizer,
        top_k: int,
    ) -> list[KnowledgeChunkHit]:
        if not self._should_trigger_rag(
            question=question, focus_ref=focus_ref, anonymizer=anonymizer
        ):
            return []

        query_parts = [anonymizer.scrub_text(question)]
        targets = [focus_ref] if focus_ref else list(anonymizer.ref_to_row.keys())[:4]
        for ref_id in targets:
            if not ref_id or ref_id not in anonymizer.ref_to_row:
                continue
            row = anonymizer.ref_to_row[ref_id]
            t_name = str(row.get("name") or "")
            code = str(row.get("item_code") or "").strip()
            stage = str(row.get("current_stage") or "").strip()
            reason = anonymizer.scrub_text(str(row.get("blocking_reason") or "").strip())
            if code:
                query_parts.append(code)
            if stage:
                query_parts.append(stage)
            if reason:
                query_parts.append(reason)
            if t_name in anonymizer._bom_diff_cache:
                diff = anonymizer._bom_diff_cache[t_name]
                if diff.get("reject_reason"):
                    query_parts.append(anonymizer.scrub_text(str(diff["reject_reason"])))
        combined_query = " ".join(part for part in query_parts if part).strip()
        if not combined_query:
            return []
        hits = self.knowledge_retriever.search(combined_query, top_k=top_k)
        deduped: dict[str, KnowledgeChunkHit] = {}
        for hit in hits:
            if hit.source_id not in deduped:
                deduped[hit.source_id] = hit
        return list(deduped.values())[:top_k]

    def _build_erp_fact_record(
        self,
        *,
        ref_id: str,
        anonymizer: TrackingAnonymizer,
        now: datetime,
        auth_header: str | None,
    ) -> ERPFactRecord:
        row = anonymizer.ref_to_row[ref_id]
        t_name = str(row.get("name") or "")
        detail = anonymizer._get_detail(t_name, auth_header=auth_header) if t_name else row
        proc = (
            anonymizer._get_procurement(t_name, auth_header=auth_header)
            if detail.get("material_request") or row.get("material_request")
            else {}
        )
        rem = anonymizer._get_reminders(t_name, auth_header=auth_header) if t_name else {}

        history_rows = detail.get("history") or []
        bom_logs = detail.get("bom_review_logs") or []
        release_return_count = sum(
            1 for h in history_rows if "退回" in str(h.get("event_type") or "")
        )
        bom_reject_count = sum(1 for b in bom_logs if str(b.get("action") or "") == "驳回")

        linked = detail.get("linked_documents") or {}
        parallel = detail.get("parallel_confirmations") or {}
        release = detail.get("material_release") or {}
        readiness = proc.get("readiness") or {}
        timers = rem.get("timers") or []
        active_timer = next((t for t in timers if int(t.get("is_active") or 0) == 1), None)

        delivery_date = str(detail.get("delivery_date") or row.get("delivery_date") or "")
        required_date = str(proc.get("schedule_date") or delivery_date)
        raw_pos = linked.get("purchase_orders") or row.get("linked_purchase_orders_list") or []
        if not raw_pos and detail.get("linked_purchase_orders"):
            raw_pos = [
                part.strip()
                for part in str(detail.get("linked_purchase_orders")).split(",")
                if part.strip()
            ]

        return ERPFactRecord(
            tracker_name=t_name,
            sales_order=str(detail.get("sales_order") or row.get("sales_order") or ""),
            customer=str(detail.get("customer") or row.get("customer") or ""),
            item_code=str(detail.get("item_code") or row.get("item_code") or ""),
            item_name=str(detail.get("item_name") or row.get("item_name") or ""),
            qty=float(detail.get("qty") or row.get("qty") or 0.0),
            uom=str(detail.get("uom") or row.get("uom") or "Nos"),
            delivery_date=delivery_date,
            required_date=required_date,
            days_to_delivery=anonymizer._days_until(delivery_date),
            days_to_required_date=anonymizer._days_until(required_date),
            current_stage=str(detail.get("current_stage") or row.get("current_stage") or ""),
            current_owner_roles=str(
                detail.get("current_owner_roles") or row.get("current_owner_roles") or ""
            ),
            blocking_reason=str(detail.get("blocking_reason") or row.get("blocking_reason") or ""),
            waiting_minutes=anonymizer._waiting_minutes(detail, rem),
            spec_confirm_status=str(
                (parallel.get("spec") or {}).get("status")
                or detail.get("spec_confirm_status")
                or row.get("spec_confirm_status")
                or ""
            ),
            sample_confirm_status=str(
                (parallel.get("sample") or {}).get("status")
                or detail.get("sample_confirm_status")
                or row.get("sample_confirm_status")
                or ""
            ),
            material_release_status=str(
                release.get("status")
                or detail.get("material_release_status")
                or row.get("material_release_status")
                or ""
            ),
            active_bom=str(linked.get("bom") or detail.get("active_bom") or ""),
            bom_review_status=str(
                detail.get("bom_review_status") or row.get("bom_review_status") or ""
            ),
            bom_reject_count=bom_reject_count,
            release_return_count=release_return_count,
            material_request=str(
                linked.get("material_request") or detail.get("material_request") or ""
            ),
            pricing_status=str(
                proc.get("pricing_status")
                or detail.get("pricing_status")
                or row.get("pricing_status")
                or ""
            ),
            missing_price_count=int(readiness.get("missing_count") or 0),
            linked_purchase_orders=[str(p) for p in raw_pos if str(p).strip()],
            remind_count=int((active_timer or {}).get("remind_count") or 0),
            is_escalated=anonymizer._is_escalated(rem),
            fact_verified=True,
            verified_at=now.isoformat(),
        )

    def _collect_facts(
        self,
        *,
        referenced_refs: list[str],
        focus_ref: str | None,
        anonymizer: TrackingAnonymizer,
        now: datetime,
        auth_header: str | None,
    ) -> list[ERPFactRecord]:
        ordered_refs: list[str] = []
        if focus_ref and focus_ref in anonymizer.ref_to_row:
            ordered_refs.append(focus_ref)
        for ref_id in referenced_refs:
            if ref_id in anonymizer.ref_to_row and ref_id not in ordered_refs:
                ordered_refs.append(ref_id)
        for ref_id, row in anonymizer.ref_to_row.items():
            if len(ordered_refs) >= 12:
                break
            if (
                ref_id not in ordered_refs
                and str(row.get("current_stage") or "") not in _COMPLETED_STAGES
            ):
                ordered_refs.append(ref_id)
        if not ordered_refs:
            ordered_refs = list(anonymizer.ref_to_row.keys())[:5]
        return [
            self._build_erp_fact_record(
                ref_id=ref_id,
                anonymizer=anonymizer,
                now=now,
                auth_header=auth_header,
            )
            for ref_id in ordered_refs
        ]

    def _default_action_for_fact(self, fact: ERPFactRecord) -> str:
        stage = fact.current_stage
        if stage == "并行研发确认":
            pending = []
            if fact.spec_confirm_status != "已通过":
                pending.append("符方（研发工程）")
            if fact.sample_confirm_status != "已通过":
                pending.append("样板确认（研发项目）")
            return f"请催办 {'、'.join(pending) or '研发团队'} 完成并行确认，以便进入物料放行。"
        if stage == "待物料放行":
            return "双确认已完成，请工程文员核验资料后执行物料放行。"
        if stage == "待BOM起草与审核":
            if fact.bom_reject_count > 0 or fact.bom_review_status == "已驳回":
                return "请结构工程师按驳回原因修订 BOM 并填写改动说明后重新提请研发主管审核。"
            if fact.bom_review_status == "待审核":
                return "请研发主管核对版本差异并完成 BOM 审核。"
            return "请结构工程师完成 BOM 起草并提交审核。"
        if stage == "待采购请购":
            return "BOM 已审核通过，请计划员核算净缺口并生成采购请购单（PR）。"
        if stage == "待单价录入":
            return (
                f"请开发采购尽快完成 {fact.missing_price_count or '缺口'} 项物料的"
                "采购单价与供应商录入，解除执行采购卡控。"
            )
        if stage == "待执行采购":
            return "单价与供应商已齐备，请执行采购按供应商拆单生成并提交正式 PO。"
        return "请责任岗位及时处理当前节点待办。"

    def _build_draft_from_fact(self, fact: ERPFactRecord) -> CopyableReminderDraft:
        target_role = fact.current_owner_roles or "当前节点责任岗位"
        action = self._default_action_for_fact(fact)
        urgency = (
            f"距需用日仅剩 {fact.days_to_required_date} 天"
            if fact.days_to_required_date is not None
            else f"交期 {fact.delivery_date}"
        )
        blocker = fact.blocking_reason or f"当前停留在「{fact.current_stage}」"
        escalation_note = "（已触发超时升级预警）" if fact.is_escalated else ""
        subject = f"【人工跟单提醒】{fact.sales_order} / {fact.item_name}（{fact.current_stage}）"
        message = (
            f"{target_role} 您好：销售订单 {fact.sales_order}（行追踪 {fact.tracker_name}，"
            f"成品 {fact.item_code} {fact.item_name}，数量 {fact.qty:g} {fact.uom}，"
            f"{urgency}）当前停留在「{fact.current_stage}」已等待 {fact.waiting_minutes} 分钟"
            f"{escalation_note}。阻塞情况：{blocker}。建议动作：{action}"
        )
        return CopyableReminderDraft(
            tracker_name=fact.tracker_name,
            sales_order=fact.sales_order,
            target_role=target_role,
            subject=subject,
            message=message,
            auto_send_allowed=False,
        )

    def _score_fact_urgency(
        self, fact: ERPFactRecord, focus_tracker: str | None
    ) -> tuple[int, int]:
        if focus_tracker and fact.tracker_name == focus_tracker:
            return (10000, fact.waiting_minutes)
        score = 0
        if fact.days_to_required_date is not None:
            if fact.days_to_required_date <= 0:
                score += 500
            elif fact.days_to_required_date <= 1:
                score += 350
            elif fact.days_to_required_date <= 3:
                score += 200
            elif fact.days_to_required_date <= 7:
                score += 80
        if fact.blocking_reason:
            score += 120
        if fact.bom_reject_count > 0 or fact.release_return_count > 0:
            score += 90
        if fact.missing_price_count > 0 or fact.current_stage == "待单价录入":
            score += 110
        if fact.is_escalated:
            score += 150
        score += min(fact.waiting_minutes, 300) // 10
        return (score, fact.waiting_minutes)

    def _run_deterministic_fallback(
        self,
        *,
        question: str,
        focus_ref: str | None,
        anonymizer: TrackingAnonymizer,
        rag_hits: list[KnowledgeChunkHit],
        tool_traces: list[ToolCallTrace],
        rounds_used: int,
        provider: LLMProvider,
        start_ts: float,
        fallback_reason: str,
        include_reminder_draft: bool,
        auth_header: str | None,
        now: datetime,
    ) -> TrackingAnalysisResponse:
        all_refs = list(anonymizer.ref_to_row.keys())
        facts = self._collect_facts(
            referenced_refs=all_refs,
            focus_ref=focus_ref,
            anonymizer=anonymizer,
            now=now,
            auth_header=auth_header,
        )
        focus_tracker = (
            str(anonymizer.ref_to_row[focus_ref].get("name") or "")
            if focus_ref and focus_ref in anonymizer.ref_to_row
            else None
        )
        active_facts = [f for f in facts if f.current_stage not in _COMPLETED_STAGES]
        completed_facts = [f for f in facts if f.current_stage in _COMPLETED_STAGES]

        active_facts.sort(
            key=lambda f: self._score_fact_urgency(f, focus_tracker),
            reverse=True,
        )

        top_recs = (
            active_facts[:3]
            if not focus_tracker
            else [f for f in active_facts if f.tracker_name == focus_tracker]
            or [f for f in facts if f.tracker_name == focus_tracker]
        )

        rag_ids = [h.source_id for h in rag_hits[:2]]
        recommended: list[RecommendedOrderItem] = []
        for idx, fact in enumerate(top_recs, start=1):
            root_cause = (
                fact.blocking_reason
                or f"停留在「{fact.current_stage}」已 {fact.waiting_minutes} 分钟"
            )
            if fact.bom_reject_count > 0:
                root_cause += f"（累计 BOM 驳回 {fact.bom_reject_count} 次）"
            if fact.release_return_count > 0:
                root_cause += f"（物料放行退回 {fact.release_return_count} 次）"
            recommended.append(
                RecommendedOrderItem(
                    tracker_name=fact.tracker_name,
                    sales_order=fact.sales_order,
                    item_code=fact.item_code,
                    item_name=fact.item_name,
                    priority_rank=idx,
                    current_stage=fact.current_stage,
                    root_cause=root_cause,
                    recommended_action=self._default_action_for_fact(fact),
                    rag_source_ids=rag_ids
                    if (fact.bom_reject_count > 0 or fact.current_stage == "待BOM起草与审核")
                    else [],
                )
            )

        rec_set = {r.tracker_name for r in recommended}
        deferred: list[DeferredOrderItem] = []
        for fact in completed_facts:
            if fact.tracker_name not in rec_set:
                deferred.append(
                    DeferredOrderItem(
                        tracker_name=fact.tracker_name,
                        sales_order=fact.sales_order,
                        item_code=fact.item_code,
                        item_name=fact.item_name,
                        current_stage=fact.current_stage,
                        defer_reason=f"当前阶段为「{fact.current_stage}」，已完结或无需优先催办。",
                    )
                )
        for fact in active_facts:
            if fact.tracker_name not in rec_set:
                deferred.append(
                    DeferredOrderItem(
                        tracker_name=fact.tracker_name,
                        sales_order=fact.sales_order,
                        item_code=fact.item_code,
                        item_name=fact.item_name,
                        current_stage=fact.current_stage,
                        defer_reason="紧急度与阻塞优先级低于当前首推项，暂缓集中催办。",
                    )
                )

        drafts: list[CopyableReminderDraft] = []
        if include_reminder_draft:
            for fact in top_recs[:2]:
                if fact.current_stage not in _COMPLETED_STAGES:
                    drafts.append(self._build_draft_from_fact(fact))

        summary_lead = (
            f"已回退确定性规则引擎：结合 ERP 实时状态与交期/阻塞优先级，"
            f"共核验 {len(facts)} 条追踪记录，优先建议跟进 {len(recommended)} 项。"
        )
        latency_ms = int((time.perf_counter() - start_ts) * 1000)
        return TrackingAnalysisResponse(
            question=question,
            focus_tracker=focus_tracker,
            erp_facts=facts,
            ai_analysis=TrackingAIAnalysis(
                summary=summary_lead,
                recommended_items=recommended,
                deferred_items=deferred,
                rag_used=bool(rag_hits),
                rag_citations=rag_hits,
            ),
            reminder_drafts=drafts,
            tool_traces=tool_traces,
            meta=TrackingMeta(
                provider=provider.provider_name,
                model=provider.model_name,
                is_local=provider.is_local,
                latency_ms=latency_ms,
                validation_passed=False,
                fallback_used=True,
                fallback_badge="已回退规则",
                fallback_reason=fallback_reason,
                rounds_used=rounds_used,
                tool_calls_count=len(tool_traces),
                privacy_scrubbed=True,
                privacy_notice=self._privacy_notice(provider),
            ),
        )

    def _validate_and_materialize_llm_output(
        self,
        *,
        raw_content: str,
        question: str,
        focus_ref: str | None,
        anonymizer: TrackingAnonymizer,
        rag_hits: list[KnowledgeChunkHit],
        tool_traces: list[ToolCallTrace],
        rounds_used: int,
        provider: LLMProvider,
        start_ts: float,
        include_reminder_draft: bool,
        auth_header: str | None,
        now: datetime,
    ) -> TrackingAnalysisResponse:
        cleaned = _strip_json_fences(raw_content)
        parsed = json.loads(cleaned)
        normalized = _normalize_llm_payload(parsed)
        llm_out = _LLMTrackingOutput.model_validate(normalized)

        # Verify all ref_ids against active session mapping (zero hallucination tolerance)
        for token in _ANY_REF_TOKEN_RE.findall(llm_out.summary):
            if anonymizer.resolve_ref_id(token) is None:
                raise ValueError(f"模型总结中引用了不存在或越界的编号：{token}")

        rec_pairs: list[tuple[str, _LLMRecommendedItem]] = []
        for item in llm_out.recommended_items:
            resolved = anonymizer.resolve_ref_id(item.ref_id)
            if resolved is None:
                raise ValueError(f"模型引用了不存在或越界的编号：{item.ref_id}")
            if any(marker in item.recommended_action for marker in _NEGATION_ACTION_MARKERS):
                raise ValueError(f"模型对推荐项 {item.ref_id} 输出了否定矛盾动作")
            rec_pairs.append((resolved, item))

        def_pairs: list[tuple[str, _LLMDeferredItem]] = []
        for d_item in llm_out.deferred_items:
            resolved = anonymizer.resolve_ref_id(d_item.ref_id)
            if resolved is None:
                raise ValueError(f"模型在暂缓项中引用了不存在的编号：{d_item.ref_id}")
            def_pairs.append((resolved, d_item))

        rec_refs = {r for r, _ in rec_pairs}
        def_refs = {r for r, _ in def_pairs}
        if rec_refs & def_refs:
            raise ValueError("同一订单行同时出现在推荐项与暂缓项中，触发规则回退")

        draft_pairs: list[tuple[str, _LLMReminderDraft]] = []
        for draft in llm_out.reminder_drafts:
            resolved = anonymizer.resolve_ref_id(draft.ref_id)
            if resolved is None:
                raise ValueError(f"模型在催办草稿中引用了不存在的编号：{draft.ref_id}")
            draft_pairs.append((resolved, draft))

        referenced_refs = (
            [r for r, _ in rec_pairs] + [r for r, _ in def_pairs] + [r for r, _ in draft_pairs]
        )
        facts = self._collect_facts(
            referenced_refs=referenced_refs,
            focus_ref=focus_ref,
            anonymizer=anonymizer,
            now=now,
            auth_header=auth_header,
        )
        facts_by_tracker = {f.tracker_name: f for f in facts}

        def _get_or_build_fact(ref_id: str) -> ERPFactRecord:
            t_name = str(anonymizer.ref_to_row[ref_id].get("name") or "")
            existing = facts_by_tracker.get(t_name)
            if existing is not None:
                return existing
            built = self._build_erp_fact_record(
                ref_id=ref_id,
                anonymizer=anonymizer,
                now=now,
                auth_header=auth_header,
            )
            facts_by_tracker[t_name] = built
            facts.append(built)
            return built

        valid_rag_ids = {h.source_id for h in rag_hits}
        rag_by_id = {h.source_id: h for h in rag_hits}

        recommended_out: list[RecommendedOrderItem] = []
        cited_hits: dict[str, KnowledgeChunkHit] = {}
        for idx, (ref_id, r_item) in enumerate(rec_pairs, start=1):
            fact = _get_or_build_fact(ref_id)
            valid_cites = [sid for sid in r_item.rag_source_ids if sid in valid_rag_ids]
            for sid in valid_cites:
                cited_hits[sid] = rag_by_id[sid]
            recommended_out.append(
                RecommendedOrderItem(
                    tracker_name=fact.tracker_name,
                    sales_order=fact.sales_order,
                    item_code=fact.item_code,
                    item_name=fact.item_name,
                    priority_rank=r_item.priority_rank or idx,
                    current_stage=fact.current_stage,
                    root_cause=anonymizer.deanonymize_text(
                        r_item.root_cause.strip()
                        or fact.blocking_reason
                        or f"当前处于「{fact.current_stage}」"
                    ),
                    recommended_action=anonymizer.deanonymize_text(
                        r_item.recommended_action.strip() or self._default_action_for_fact(fact)
                    ),
                    rag_source_ids=valid_cites,
                )
            )

        deferred_out: list[DeferredOrderItem] = []
        for ref_id, d_item in def_pairs:
            fact = _get_or_build_fact(ref_id)
            deferred_out.append(
                DeferredOrderItem(
                    tracker_name=fact.tracker_name,
                    sales_order=fact.sales_order,
                    item_code=fact.item_code,
                    item_name=fact.item_name,
                    current_stage=fact.current_stage,
                    defer_reason=anonymizer.deanonymize_text(
                        d_item.defer_reason.strip()
                        or f"当前状态为「{fact.current_stage}」，暂缓处理"
                    ),
                )
            )

        drafts_out: list[CopyableReminderDraft] = []
        if include_reminder_draft:
            for ref_id, draft in draft_pairs:
                fact = _get_or_build_fact(ref_id)
                if fact.current_stage in _COMPLETED_STAGES:
                    continue
                msg = anonymizer.deanonymize_text(draft.message.strip())
                subj = anonymizer.deanonymize_text(draft.subject.strip())
                if fact.sales_order not in msg:
                    msg = f"【{fact.sales_order} / {fact.tracker_name}】{msg}"
                drafts_out.append(
                    CopyableReminderDraft(
                        tracker_name=fact.tracker_name,
                        sales_order=fact.sales_order,
                        target_role=draft.target_role.strip()
                        or fact.current_owner_roles
                        or "责任岗位",
                        subject=subj or f"【人工跟单提醒】{fact.sales_order} / {fact.item_name}",
                        message=msg,
                        auto_send_allowed=False,
                    )
                )
            if not drafts_out and recommended_out:
                first_fact = facts_by_tracker.get(recommended_out[0].tracker_name)
                if first_fact and first_fact.current_stage not in _COMPLETED_STAGES:
                    drafts_out.append(self._build_draft_from_fact(first_fact))

        # Preserve all retrieved RAG hits if citations were empty but RAG retrieved relevant context
        final_citations = list(cited_hits.values()) if cited_hits else rag_hits
        focus_tracker = (
            str(anonymizer.ref_to_row[focus_ref].get("name") or "")
            if focus_ref and focus_ref in anonymizer.ref_to_row
            else None
        )
        latency_ms = int((time.perf_counter() - start_ts) * 1000)

        return TrackingAnalysisResponse(
            question=question,
            focus_tracker=focus_tracker,
            erp_facts=facts,
            ai_analysis=TrackingAIAnalysis(
                summary=anonymizer.deanonymize_text(llm_out.summary.strip()),
                recommended_items=recommended_out,
                deferred_items=deferred_out,
                rag_used=bool(final_citations),
                rag_citations=final_citations,
            ),
            reminder_drafts=drafts_out,
            tool_traces=tool_traces,
            meta=TrackingMeta(
                provider=provider.provider_name,
                model=provider.model_name,
                is_local=provider.is_local,
                latency_ms=latency_ms,
                validation_passed=True,
                fallback_used=False,
                fallback_badge="",
                fallback_reason="",
                rounds_used=rounds_used,
                tool_calls_count=len(tool_traces),
                privacy_scrubbed=True,
                privacy_notice=self._privacy_notice(provider),
            ),
        )

    def _run_analysis(
        self,
        *,
        endpoint: str,
        question: str,
        tracker_name: str | None,
        sales_order: str | None,
        include_reminder_draft: bool,
        top_k: int,
        provider_mode: RequestedProviderMode,
        auth_header: str | None,
    ) -> TrackingAnalysisResponse:
        start_ts = time.perf_counter()
        now = self.now_fn()
        provider = self.llm_router.resolve(provider_mode)

        trackers = self.erp_adapter.list_trackers(
            sales_order=sales_order,
            auth_header=auth_header,
        )
        if tracker_name and not any(t.get("name") == tracker_name for t in trackers):
            # Will raise 404 ERPAdapterError if nonexistent
            detail = self.erp_adapter.get_tracker_detail(tracker_name, auth_header=auth_header)
            if detail:
                trackers.append(detail)

        anonymizer = TrackingAnonymizer(
            trackers=trackers,
            erp_adapter=self.erp_adapter,
            now=now,
            auth_header=auth_header,
        )

        focus_ref: str | None = None
        if tracker_name:
            focus_ref = anonymizer.tracker_to_ref.get(tracker_name)
        elif sales_order:
            ord_id = anonymizer.so_to_order_group.get(sales_order)
            if ord_id:
                refs = anonymizer.order_group_to_refs.get(ord_id, [])
                if refs:
                    focus_ref = refs[0]

        if not anonymizer.ref_to_row:
            latency_ms = int((time.perf_counter() - start_ts) * 1000)
            self.audit_logger.record(
                endpoint=endpoint,
                provider=provider.provider_name,
                model=provider.model_name,
                latency_ms=latency_ms,
                validation_passed=True,
                fallback_used=False,
                rag_hit_count=0,
                tool_calls=[],
                input_kind="empty_queue",
            )
            return TrackingAnalysisResponse(
                question=question,
                focus_tracker=tracker_name,
                erp_facts=[],
                ai_analysis=TrackingAIAnalysis(
                    summary="当前 ERPNext 中暂无可追踪的销售订单行（SO Line）。",
                    recommended_items=[],
                    deferred_items=[],
                    rag_used=False,
                    rag_citations=[],
                ),
                reminder_drafts=[],
                tool_traces=[],
                meta=TrackingMeta(
                    provider=provider.provider_name,
                    model=provider.model_name,
                    is_local=provider.is_local,
                    latency_ms=latency_ms,
                    validation_passed=True,
                    fallback_used=False,
                    rounds_used=0,
                    tool_calls_count=0,
                    privacy_scrubbed=True,
                    privacy_notice=self._privacy_notice(provider),
                ),
            )

        registry: ToolRegistry = build_default_tool_registry(
            self.erp_adapter,
            max_tool_calls=self.max_tool_calls,
            session_context=anonymizer,
        )

        scrubbed_question = anonymizer.scrub_text(question)
        queue_summary = anonymizer.build_queue_summary_for_llm()
        focus_hint = f"\n重点诊断对象：{focus_ref}" if focus_ref else ""

        system_prompt = (
            "你是离散五金制造 ERP 的严格只读智能跟单分析助手。\n"
            "你必须遵守以下规则：\n"
            "1. 所有编号均已脱敏（如 ITEM-001、ORD-001），严禁编造任何未在上下文"
            "或工具结果中出现的编号。\n"
            "2. 请优先调用只读工具核查细节：需要全貌或过滤时调 "
            "get_active_tracking_queue；"
            "需要并行确认/阻塞详情调 get_so_line_detail；"
            "需要退回/驳回历史调 get_workflow_return_history；"
            "需要 BOM 差异调 get_bom_version_diff；"
            "需要净缺口/缺价状态调 get_net_shortage_and_pricing_status；"
            "需要催办计时与升级状态调 get_reminder_records。\n"
            "3. 最终只输出合法 JSON 对象，格式如下：\n"
            "{\n"
            '  "summary": "简明中文结论",\n'
            '  "recommended_items": [\n'
            '    {"ref_id": "ITEM-001", "priority_rank": 1, "root_cause": "根因", '
            '"recommended_action": "具体可执行动作", "rag_source_ids": ["KB-..."]}\n'
            "  ],\n"
            '  "deferred_items": [\n'
            '    {"ref_id": "ITEM-002", "defer_reason": "暂缓或已完结原因"}\n'
            "  ],\n"
            '  "reminder_drafts": [\n'
            '    {"ref_id": "ITEM-001", "target_role": "岗位", '
            '"subject": "标题", "message": "中文催办文案"}\n'
            "  ]\n"
            "}\n"
            "4. 任何被否定、暂缓、不优先处理或已完结的条目只能放进 deferred_items，"
            "严禁放进 recommended_items。"
        )
        user_prompt = (
            f"用户问题：{scrubbed_question}{focus_hint}\n\n"
            f"当前脱敏队列摘要（共 {len(queue_summary)} 条）：\n"
            f"{json.dumps(queue_summary, ensure_ascii=False)}"
        )

        messages: list[LLMMessage] = [
            LLMMessage(role="system", content=system_prompt),
            LLMMessage(role="user", content=user_prompt),
        ]

        tool_traces: list[ToolCallTrace] = []
        rounds_used = 0
        final_content = ""
        rag_hits: list[KnowledgeChunkHit] = []
        rag_injected = False
        fallback_reason = ""

        try:
            tool_schemas = registry.get_openai_tool_schemas()
            tool_round_cap = max(1, self.max_rounds - 1) if self.max_rounds > 1 else 1

            def _make_rag_message() -> LLMMessage:
                rag_payload = [
                    {
                        "source_id": h.source_id,
                        "category": h.category,
                        "title": h.title,
                        "snippet": anonymizer.scrub_text(h.snippet),
                    }
                    for h in rag_hits
                ]
                return LLMMessage(
                    role="user",
                    content=(
                        "按需检索到的工程知识库参考片段"
                        "（仅可引用真实 source_id）：\n"
                        f"{json.dumps(rag_payload, ensure_ascii=False)}"
                    ),
                )

            for round_idx in range(1, tool_round_cap + 1):
                rounds_used = round_idx
                resp = provider.complete(
                    messages,
                    options=LLMRequestOptions(
                        temperature=0.1,
                        max_tokens=2048,
                        json_mode=False,
                        tools=tool_schemas,
                    ),
                )
                if resp.tool_calls:
                    messages.append(
                        LLMMessage(
                            role="assistant",
                            content=resp.content,
                            tool_calls=resp.tool_calls,
                        )
                    )
                    budget_hit = False
                    for tc in resp.tool_calls:
                        try:
                            tool_out, trace = registry.execute(
                                tc.name,
                                tc.arguments_json,
                                call_count=len(tool_traces),
                                round_index=round_idx,
                                auth_header=auth_header,
                            )
                            tool_traces.append(trace)
                            messages.append(
                                LLMMessage(
                                    role="tool",
                                    name=tc.name,
                                    tool_call_id=tc.id,
                                    content=json.dumps(tool_out, ensure_ascii=False),
                                )
                            )
                        except ToolExecutionError as exc:
                            tool_traces.append(
                                ToolCallTrace(
                                    tool_name=tc.name,
                                    arguments_summary=tc.arguments_json[:120],
                                    ok=False,
                                    latency_ms=0,
                                    round_index=round_idx,
                                    error=str(exc),
                                )
                            )
                            budget_hit = True
                            break

                    if not rag_injected:
                        rag_hits = self._retrieve_knowledge_on_demand(
                            question=question,
                            focus_ref=focus_ref,
                            anonymizer=anonymizer,
                            top_k=top_k,
                        )
                        if rag_hits:
                            rag_injected = True
                            messages.append(_make_rag_message())
                    if budget_hit:
                        break
                    continue

                final_content = resp.content
                break

            if not rag_injected:
                rag_hits = self._retrieve_knowledge_on_demand(
                    question=question,
                    focus_ref=focus_ref,
                    anonymizer=anonymizer,
                    top_k=top_k,
                )

            if not final_content.strip():
                rounds_used += 1
                if rag_hits and not rag_injected:
                    messages.append(_make_rag_message())
                messages.append(
                    LLMMessage(
                        role="user",
                        content=(
                            "请基于以上只读工具结果与知识片段，"
                            "直接输出符合约束的严格 JSON 对象。"
                        ),
                    )
                )
                synth = provider.complete(
                    messages,
                    options=LLMRequestOptions(temperature=0.1, max_tokens=2048, json_mode=True),
                )
                final_content = synth.content

            response = self._validate_and_materialize_llm_output(
                raw_content=final_content,
                question=question,
                focus_ref=focus_ref,
                anonymizer=anonymizer,
                rag_hits=rag_hits,
                tool_traces=tool_traces,
                rounds_used=rounds_used,
                provider=provider,
                start_ts=start_ts,
                include_reminder_draft=include_reminder_draft,
                auth_header=auth_header,
                now=now,
            )
            self.audit_logger.record(
                endpoint=endpoint,
                provider=provider.provider_name,
                model=provider.model_name,
                latency_ms=response.meta.latency_ms,
                validation_passed=True,
                fallback_used=False,
                rag_hit_count=len(response.ai_analysis.rag_citations),
                tool_calls=[t.tool_name for t in tool_traces],
                input_kind="single_order" if focus_ref else "queue_query",
                status="ok",
            )
            return response

        except LLMError as exc:
            fallback_reason = f"外部模型不可用或超时：{exc}"
        except (json.JSONDecodeError, ValidationError, ValueError) as exc:
            fallback_reason = f"模型输出未通过强 Schema / 事实核验：{exc}"

        if not rag_hits:
            rag_hits = self._retrieve_knowledge_on_demand(
                question=question,
                focus_ref=focus_ref,
                anonymizer=anonymizer,
                top_k=top_k,
            )

        fallback_resp = self._run_deterministic_fallback(
            question=question,
            focus_ref=focus_ref,
            anonymizer=anonymizer,
            rag_hits=rag_hits,
            tool_traces=tool_traces,
            rounds_used=rounds_used,
            provider=provider,
            start_ts=start_ts,
            fallback_reason=fallback_reason,
            include_reminder_draft=include_reminder_draft,
            auth_header=auth_header,
            now=now,
        )
        self.audit_logger.record(
            endpoint=endpoint,
            provider=provider.provider_name,
            model=provider.model_name,
            latency_ms=fallback_resp.meta.latency_ms,
            validation_passed=False,
            fallback_used=True,
            rag_hit_count=len(fallback_resp.ai_analysis.rag_citations),
            tool_calls=[t.tool_name for t in tool_traces],
            input_kind="single_order" if focus_ref else "queue_query",
            status="fallback",
            error_code="tracking_fallback",
        )
        return fallback_resp

    def query(
        self,
        *,
        question: str,
        tracker_name: str | None = None,
        sales_order: str | None = None,
        include_reminder_draft: bool = True,
        top_k: int = 3,
        provider_mode: RequestedProviderMode = "default",
        auth_header: str | None = None,
    ) -> TrackingAnalysisResponse:
        return self._run_analysis(
            endpoint="/api/v1/tracking/query",
            question=question,
            tracker_name=tracker_name,
            sales_order=sales_order,
            include_reminder_draft=include_reminder_draft,
            top_k=top_k,
            provider_mode=provider_mode,
            auth_header=auth_header,
        )

    def diagnose_tracker(
        self,
        *,
        tracker_name: str,
        question: str,
        include_reminder_draft: bool = True,
        top_k: int = 3,
        provider_mode: RequestedProviderMode = "default",
        auth_header: str | None = None,
    ) -> TrackingAnalysisResponse:
        return self._run_analysis(
            endpoint="/api/v1/tracking/diagnose",
            question=question,
            tracker_name=tracker_name,
            sales_order=None,
            include_reminder_draft=include_reminder_draft,
            top_k=top_k,
            provider_mode=provider_mode,
            auth_header=auth_header,
        )
