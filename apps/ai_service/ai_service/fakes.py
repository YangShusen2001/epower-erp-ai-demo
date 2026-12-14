from __future__ import annotations

from collections import deque
from collections.abc import Callable
from threading import Lock
from typing import Any

from ai_service.interfaces.erp import (
    BOMDraftCreatedResult,
    BOMDraftItemInput,
    ERPAdapterError,
    MasterDataSnapshot,
    PricingConfirmItemInput,
    PricingUpdatedResult,
    SOConfirmInput,
    SOCreatedResult,
)
from ai_service.interfaces.llm import LLMMessage, LLMRequestOptions, LLMResponse


class FakeLLMProvider:
    """Deterministic fake LLMProvider for zero-Docker FastAPI TestClient & eval tests."""

    def __init__(
        self,
        *,
        provider_name: str = "fake_llm",
        model_name: str = "fake-model",
        is_local: bool = False,
        responses: list[str | Exception | LLMResponse] | None = None,
        handler: Callable[[list[LLMMessage], LLMRequestOptions], str | LLMResponse] | None = None,
    ) -> None:
        self.provider_name = provider_name
        self.model_name = model_name
        self.is_local = is_local
        self._queue: deque[str | Exception | LLMResponse] = deque(responses or [])
        self._handler = handler
        self.calls: list[list[LLMMessage]] = []

    def push(self, item: str | Exception | LLMResponse) -> None:
        self._queue.append(item)

    def complete(
        self,
        messages: list[LLMMessage],
        *,
        options: LLMRequestOptions | None = None,
    ) -> LLMResponse:
        self.calls.append(messages)
        opts = options or LLMRequestOptions()
        if self._queue:
            nxt = self._queue.popleft()
            if isinstance(nxt, Exception):
                raise nxt
            if isinstance(nxt, LLMResponse):
                return nxt
            return LLMResponse(
                content=nxt,
                provider=self.provider_name,
                model=self.model_name,
                is_local=self.is_local,
                latency_ms=5,
            )
        if self._handler is not None:
            out = self._handler(messages, opts)
            if isinstance(out, LLMResponse):
                return out
            return LLMResponse(
                content=out,
                provider=self.provider_name,
                model=self.model_name,
                is_local=self.is_local,
                latency_ms=5,
            )
        return LLMResponse(
            content="{}",
            provider=self.provider_name,
            model=self.model_name,
            is_local=self.is_local,
            latency_ms=1,
        )


class InMemoryERPAdapter:
    """Stateful in-memory ERPAdapter enforcing ERPNext-equivalent business & RBAC gates."""

    def __init__(
        self,
        *,
        customers: list[str] | None = None,
        items: list[dict[str, str]] | None = None,
        suppliers: list[str] | None = None,
        trackers: list[dict[str, Any]] | None = None,
        workbenches: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.customers: list[str] = list(customers or ["华东精密客户", "华南五金客户"])
        self.items: list[dict[str, str]] = list(
            items
            or [
                {"item_code": "FG-LOCK-01", "item_name": "精密门锁外壳", "uom": "Nos"},
                {"item_code": "FG-HINGE-02", "item_name": "不锈钢合页", "uom": "Nos"},
                {"item_code": "RM-STEEL-304", "item_name": "304不锈钢板", "uom": "Kg"},
                {"item_code": "RM-SCREW-M4", "item_name": "M4内六角螺丝", "uom": "Nos"},
                {"item_code": "RM-NUT-M4", "item_name": "M4防松螺母", "uom": "Nos"},
            ]
        )
        self.suppliers: list[str] = list(suppliers or ["华南金属供应商", "华东紧固件供应商"])
        self.trackers: dict[str, dict[str, Any]] = {
            str(t["name"]): dict(t)
            for t in (
                trackers
                or [
                    {
                        "name": "TRK-0001",
                        "sales_order": "SAL-ORD-2026-0001",
                        "customer": "华东精密客户",
                        "item_code": "FG-LOCK-01",
                        "item_name": "精密门锁外壳",
                        "qty": 50.0,
                        "uom": "Nos",
                        "delivery_date": "2026-12-30",
                        "current_stage": "待建BOM",
                        "active_bom": "",
                        "bom_review_status": "未开始",
                        "material_request": "",
                        "pricing_status": "未开始",
                    },
                    {
                        "name": "TRK-0002",
                        "sales_order": "SAL-ORD-2026-0001",
                        "customer": "华东精密客户",
                        "item_code": "FG-HINGE-02",
                        "item_name": "不锈钢合页",
                        "qty": 100.0,
                        "uom": "Nos",
                        "delivery_date": "2026-12-28",
                        "current_stage": "待录入采购单价",
                        "active_bom": "BOM-FG-HINGE-02-001",
                        "bom_review_status": "已通过",
                        "material_request": "MAT-MR-2026-0002",
                        "currency": "CNY",
                        "pricing_status": "待录价",
                    },
                ]
            )
        }
        self.workbenches: dict[str, dict[str, Any]] = dict(
            workbenches
            or {
                "TRK-0002": {
                    "tracker": "TRK-0002",
                    "sales_order": "SAL-ORD-2026-0001",
                    "item_code": "FG-HINGE-02",
                    "current_stage": "待录入采购单价",
                    "pricing_status": "待录价",
                    "material_request": "MAT-MR-2026-0002",
                    "currency": "CNY",
                    "items": [
                        {
                            "material_request_item": "MRI-001",
                            "item_code": "RM-STEEL-304",
                            "item_name": "304不锈钢板",
                            "qty": 40.0,
                            "uom": "Kg",
                            "historical_prices": [
                                {
                                    "source": "历史采购订单",
                                    "currency": "CNY",
                                    "rate": 25.0,
                                    "supplier": "华南金属供应商",
                                },
                                {
                                    "source": "采购价目表",
                                    "currency": "CNY",
                                    "rate": 24.0,
                                    "supplier": "华南金属供应商",
                                },
                            ],
                        },
                        {
                            "material_request_item": "MRI-002",
                            "item_code": "RM-SCREW-M4",
                            "item_name": "M4内六角螺丝",
                            "qty": 400.0,
                            "uom": "Nos",
                            "historical_prices": [
                                {
                                    "source": "历史采购订单",
                                    "currency": "CNY",
                                    "rate": 0.5,
                                    "supplier": "华东紧固件供应商",
                                }
                            ],
                        },
                    ],
                }
            }
        )
        self.receipts: dict[str, dict[str, Any]] = {}
        self.write_lock = Lock()
        self.created_sales_orders: list[dict[str, Any]] = []
        self.created_boms: list[dict[str, Any]] = []
        self.recorded_prices: list[dict[str, Any]] = []
        self.bom_diffs: dict[str, dict[str, Any]] = {}
        self.reminders: dict[str, dict[str, Any]] = {}
        self.shortage_previews: dict[str, dict[str, Any]] = {}

    def _check_auth_role(self, auth_header: str | None, *, denied_tokens: tuple[str, ...]) -> None:
        if auth_header and any(tok in auth_header for tok in denied_tokens):
            raise ERPAdapterError(403, "当前账号角色无权执行该 ERP 操作")

    def list_trackers(
        self,
        *,
        sales_order: str | None = None,
        current_stage: str | None = None,
        customer: str | None = None,
        auth_header: str | None = None,
    ) -> list[dict[str, Any]]:
        rows = list(self.trackers.values())
        if sales_order:
            rows = [r for r in rows if r.get("sales_order") == sales_order]
        if current_stage:
            rows = [r for r in rows if r.get("current_stage") == current_stage]
        if customer:
            rows = [r for r in rows if r.get("customer") == customer]
        return rows

    def get_tracker_detail(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        if tracker_name not in self.trackers:
            raise ERPAdapterError(404, f"未找到销售订单行追踪记录: {tracker_name}")
        return dict(self.trackers[tracker_name])

    def get_procurement_detail(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        if tracker_name not in self.trackers:
            raise ERPAdapterError(404, f"未找到销售订单行追踪记录: {tracker_name}")
        tracker = self.trackers[tracker_name]
        wb = self.workbenches.get(tracker_name)
        is_non_purchasing = bool(
            auth_header and any(tok in auth_header for tok in ("sales-only", "non-purchasing"))
        )
        items_out: list[dict[str, Any]] = []
        missing_count = 0
        if wb:
            for row in wb.get("items", []):
                has_price = bool(row.get("confirmed_rate")) and bool(row.get("designated_supplier"))
                if not has_price:
                    missing_count += 1
                entry: dict[str, Any] = {
                    "material_request_item": row.get("material_request_item", ""),
                    "item_code": row.get("item_code", ""),
                    "item_name": row.get("item_name", row.get("item_code", "")),
                    "qty": float(row.get("qty") or 0.0),
                    "uom": row.get("uom", "Nos"),
                    "schedule_date": str(
                        row.get("schedule_date") or wb.get("schedule_date") or ""
                    ),
                    "gross_qty": float(row.get("gross_qty") or row.get("qty") or 0.0),
                    "available_qty": float(row.get("available_qty") or 0.0),
                    "on_time_ordered_qty": float(row.get("on_time_ordered_qty") or 0.0),
                    "designated_supplier": str(row.get("designated_supplier") or ""),
                    "is_priced": has_price,
                }
                if not is_non_purchasing:
                    entry["confirmed_rate"] = row.get("confirmed_rate")
                items_out.append(entry)
        mr_name = str((wb or {}).get("material_request") or tracker.get("material_request") or "")
        is_ready = bool(items_out) and missing_count == 0
        blocking_reason = (
            str(tracker.get("blocking_reason") or "")
            if missing_count == 0
            else f"仍有 {missing_count} 项物料未录入采购单价或未指定供应商"
        )
        return {
            "tracker": tracker_name,
            "sales_order": str(tracker.get("sales_order") or ""),
            "item_code": str(tracker.get("item_code") or ""),
            "current_stage": str(tracker.get("current_stage") or ""),
            "pricing_status": str(tracker.get("pricing_status") or "未开始"),
            "blocking_reason": blocking_reason,
            "material_request": mr_name,
            "schedule_date": str(
                (wb or {}).get("schedule_date") or tracker.get("required_date") or ""
            ),
            "readiness": {
                "is_ready": is_ready,
                "missing_count": missing_count,
                "blocking_reason": blocking_reason,
            },
            "items": items_out,
            "purchase_orders": list(tracker.get("linked_purchase_orders_list") or []),
        }

    def preview_net_shortage(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        if tracker_name not in self.trackers:
            raise ERPAdapterError(404, f"未找到销售订单行追踪记录: {tracker_name}")
        if tracker_name in self.shortage_previews:
            return dict(self.shortage_previews[tracker_name])
        tracker = self.trackers[tracker_name]
        wb = self.workbenches.get(tracker_name)
        lines: list[dict[str, Any]] = []
        if wb:
            for row in wb.get("items", []):
                qty = float(row.get("qty") or 0.0)
                lines.append(
                    {
                        "item_code": row.get("item_code", ""),
                        "item_name": row.get("item_name", row.get("item_code", "")),
                        "uom": row.get("uom", "Nos"),
                        "gross_qty": float(row.get("gross_qty") or qty),
                        "available_qty": float(row.get("available_qty") or 0.0),
                        "on_time_ordered_qty": float(row.get("on_time_ordered_qty") or 0.0),
                        "net_shortage": qty,
                        "required_date": str(
                            row.get("schedule_date")
                            or wb.get("schedule_date")
                            or tracker.get("delivery_date")
                            or ""
                        ),
                    }
                )
        shortage_lines = [line for line in lines if float(line.get("net_shortage") or 0.0) > 0]
        return {
            "tracker": tracker_name,
            "bom": str(tracker.get("active_bom") or ""),
            "required_date": str(
                (wb or {}).get("schedule_date") or tracker.get("delivery_date") or ""
            ),
            "is_materials_ready": tracker.get("current_stage") == "齐料完成",
            "lines": lines,
            "shortage_lines": shortage_lines,
        }

    def get_pr_pricing_workbench(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        self._check_auth_role(auth_header, denied_tokens=("sales-only", "non-purchasing"))
        if tracker_name not in self.workbenches:
            raise ERPAdapterError(404, f"未找到 {tracker_name} 的采购请购单（PR）核价台")
        return dict(self.workbenches[tracker_name])

    def get_bom_version_diff(
        self,
        bom_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        return dict(
            self.bom_diffs.get(
                bom_name,
                {"current_bom": bom_name, "added": [], "removed": [], "changed": []},
            )
        )

    def get_reminder_status(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        return dict(
            self.reminders.get(
                tracker_name,
                {"tracker": tracker_name, "timers": [], "logs": []},
            )
        )

    def get_master_data(self, *, auth_header: str | None = None) -> MasterDataSnapshot:
        return MasterDataSnapshot(
            customers=list(self.customers),
            items=list(self.items),
            suppliers=list(self.suppliers),
        )

    def confirm_draft(
        self, draft_id: str, kind: str, payload: dict[str, Any], *, auth_header: str | None = None
    ) -> dict[str, Any]:
        with self.write_lock:
            if draft_id not in self.receipts:
                if kind == "so":
                    data = self.create_sales_order(
                        SOConfirmInput.model_validate(payload), auth_header=auth_header
                    ).model_dump()
                elif kind == "bom":
                    data = self.create_bom_draft(
                        payload["tracker_name"],
                        [BOMDraftItemInput.model_validate(i) for i in payload["items"]],
                        auth_header=auth_header,
                    ).model_dump()
                else:
                    data = self.record_pr_item_pricing(
                        payload["tracker_name"],
                        [PricingConfirmItemInput.model_validate(i) for i in payload["items"]],
                        auth_header=auth_header,
                    ).model_dump()
                self.receipts[draft_id] = data
            return self.receipts[draft_id]

    def create_sales_order(
        self,
        payload: SOConfirmInput,
        *,
        auth_header: str | None = None,
    ) -> SOCreatedResult:
        self._check_auth_role(auth_header, denied_tokens=("non-sales",))
        if payload.customer not in self.customers:
            raise ERPAdapterError(422, f"客户不存在: {payload.customer}")
        valid_codes = {it["item_code"] for it in self.items}
        for line in payload.items:
            if line.item_code not in valid_codes:
                raise ERPAdapterError(422, f"物料不存在: {line.item_code}")

        so_name = f"SAL-ORD-2026-{len(self.created_sales_orders) + 101:04d}"
        docstatus = 1 if payload.submit else 0
        created_trackers: list[str] = []
        if docstatus == 1:
            for idx, line in enumerate(payload.items, start=1):
                trk = f"TRK-{len(self.trackers) + 1:04d}"
                self.trackers[trk] = {
                    "name": trk,
                    "sales_order": so_name,
                    "so_item_idx": idx,
                    "customer": payload.customer,
                    "item_code": line.item_code,
                    "qty": line.qty,
                    "delivery_date": line.delivery_date or payload.delivery_date,
                    "current_stage": "并行研发确认",
                    "active_bom": "",
                    "bom_review_status": "未开始",
                }
                created_trackers.append(trk)

        self.created_sales_orders.append(
            {
                "sales_order": so_name,
                "customer": payload.customer,
                "delivery_date": payload.delivery_date,
                "docstatus": docstatus,
                "items": [line.model_dump() for line in payload.items],
            }
        )
        return SOCreatedResult(
            sales_order=so_name,
            docstatus=docstatus,
            customer=payload.customer,
            delivery_date=payload.delivery_date,
            trackers=created_trackers,
        )

    def create_bom_draft(
        self,
        tracker_name: str,
        items: list[BOMDraftItemInput],
        *,
        auth_header: str | None = None,
    ) -> BOMDraftCreatedResult:
        self._check_auth_role(auth_header, denied_tokens=("sales-only", "non-struct"))
        if tracker_name not in self.trackers:
            raise ERPAdapterError(404, f"未找到销售订单行追踪记录: {tracker_name}")
        tracker = self.trackers[tracker_name]
        if tracker.get("current_stage") in ("已取消", "已完成PO下单", "齐料完成"):
            raise ERPAdapterError(422, f"当前阶段「{tracker.get('current_stage')}」不允许起草 BOM")
        if tracker.get("active_bom"):
            raise ERPAdapterError(422, f"该销售订单行已关联物料清单 {tracker['active_bom']}")
        valid_codes = {it["item_code"] for it in self.items}
        for line in items:
            if line.item_code not in valid_codes:
                raise ERPAdapterError(422, f"子物料不存在: {line.item_code}")

        bom_name = f"BOM-{tracker['item_code']}-{len(self.created_boms) + 1:03d}"
        tracker["active_bom"] = bom_name
        tracker["bom_review_status"] = "草稿"
        self.created_boms.append(
            {
                "bom_name": bom_name,
                "tracker": tracker_name,
                "items": [i.model_dump() for i in items],
            }
        )
        return BOMDraftCreatedResult(
            bom_name=bom_name,
            tracker=tracker_name,
            revision_no=1,
            review_status="草稿",
        )

    def record_pr_item_pricing(
        self,
        tracker_name: str,
        items: list[PricingConfirmItemInput],
        *,
        auth_header: str | None = None,
    ) -> PricingUpdatedResult:
        self._check_auth_role(auth_header, denied_tokens=("sales-only", "non-purchasing"))
        if tracker_name not in self.workbenches:
            raise ERPAdapterError(404, f"当前订单行尚未生成采购请购单（PR）: {tracker_name}")
        wb = self.workbenches[tracker_name]
        wb_items = {row["item_code"]: row for row in wb.get("items", [])}
        for entry in items:
            if entry.item_code not in wb_items:
                raise ERPAdapterError(422, f"物料 {entry.item_code} 不在当前请购单明细中")
            if entry.supplier not in self.suppliers:
                raise ERPAdapterError(422, f"供应商不存在: {entry.supplier}")
            if entry.unit_price <= 0:
                raise ERPAdapterError(422, f"物料 {entry.item_code} 单价必须大于 0")
            wb_items[entry.item_code]["confirmed_rate"] = entry.unit_price
            wb_items[entry.item_code]["designated_supplier"] = entry.supplier

        missing = sum(
            1
            for row in wb.get("items", [])
            if not row.get("confirmed_rate") or not row.get("designated_supplier")
        )
        is_ready = missing == 0
        self.trackers[tracker_name]["pricing_status"] = "已完成" if is_ready else "部分录价"
        self.trackers[tracker_name]["current_stage"] = (
            "待执行采购" if is_ready else "待录入采购单价"
        )
        self.recorded_prices.append(
            {"tracker": tracker_name, "items": [i.model_dump() for i in items]}
        )
        return PricingUpdatedResult(
            tracker=tracker_name,
            material_request=str(wb.get("material_request") or ""),
            current_stage=str(self.trackers[tracker_name]["current_stage"]),
            pricing_status=str(self.trackers[tracker_name]["pricing_status"]),
            is_ready=is_ready,
            missing_count=missing,
            blocking_reason="" if is_ready else f"仍有 {missing} 项物料未完成录价",
        )
