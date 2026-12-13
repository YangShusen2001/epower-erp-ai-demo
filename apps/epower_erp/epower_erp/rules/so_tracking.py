from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from epower_erp.rules.rbac import strip_sensitive_purchasing_fields

STAGE_PARALLEL_RD = "并行研发确认"
STAGE_PENDING_RELEASE = "待物料放行"
STAGE_PENDING_BOM = "待BOM起草与审核"
STAGE_PENDING_PR = "待采购请购"
STAGE_PENDING_PRICING = "待单价录入"
STAGE_PENDING_PO = "待执行采购"
STAGE_PO_COMPLETED = "采购完成"
STAGE_MATERIALS_READY = "齐料完成"
STAGE_CANCELLED = "已取消"

ALL_TRACKER_STAGES: tuple[str, ...] = (
    STAGE_PARALLEL_RD,
    STAGE_PENDING_RELEASE,
    STAGE_PENDING_BOM,
    STAGE_PENDING_PR,
    STAGE_PENDING_PRICING,
    STAGE_PENDING_PO,
    STAGE_PO_COMPLETED,
    STAGE_MATERIALS_READY,
    STAGE_CANCELLED,
)

CONFIRM_PENDING = "待确认"
CONFIRM_APPROVED = "已通过"
CONFIRM_RETURNED = "已退回"

RELEASE_NOT_STARTED = "未开始"
BOM_NOT_STARTED = "未开始"
PRICING_NOT_STARTED = "未开始"

INITIAL_BLOCKING_REASON = "等待符方与样板确认完成"
INITIAL_OWNER_ROLES = "研发工程, 研发项目"


@dataclass(frozen=True)
class SalesOrderLineInput:
    """Normalized Sales Order Item fields required to initialize a tracker."""

    sales_order_item: str
    idx: int
    item_code: str
    item_name: str
    qty: float
    uom: str
    delivery_date: date | str | None
    conversion_factor: float = 1.0
    stock_qty: float | None = None
    stock_uom: str = ""


@dataclass(frozen=True)
class HistoryEntrySpec:
    """Immutable specification of an audit row in SO Line Tracker History."""

    event_time: datetime
    event_type: str
    from_stage: str
    to_stage: str
    actor: str
    actor_role: str
    note: str


@dataclass(frozen=True)
class TrackerInitSpec:
    """Initial 1:1 SO Line Tracker state produced upon Sales Order submission."""

    sales_order: str
    sales_order_item: str
    so_item_idx: int
    customer: str
    item_code: str
    item_name: str
    qty: float
    uom: str
    stock_qty: float
    stock_uom: str
    conversion_factor: float
    delivery_date: date
    current_stage: str
    spec_confirm_status: str
    sample_confirm_status: str
    material_release_status: str
    bom_review_status: str
    pricing_status: str
    blocking_reason: str
    current_owner_roles: str
    stage_entered_at: datetime
    initial_history: HistoryEntrySpec


def coerce_date(value: date | datetime | str | None) -> date | None:
    """Coerce date, datetime, or ISO date string into a date object."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    cleaned = value.strip()
    if not cleaned:
        return None
    return date.fromisoformat(cleaned)


_coerce_date = coerce_date


def build_initial_tracker_specs(
    sales_order: str,
    customer: str,
    order_delivery_date: date | datetime | str | None,
    items: Sequence[SalesOrderLineInput],
    actor: str,
    actor_role: str,
    now: datetime,
) -> list[TrackerInitSpec]:
    """Validate SO lines and construct 1:1 initial SO Line Tracker specifications."""
    if not sales_order.strip():
        raise ValueError("销售订单号不能为空")
    if not customer.strip():
        raise ValueError("客户不能为空")
    if not items:
        raise ValueError("销售订单必须至少包含一条成品明细行")

    header_date = _coerce_date(order_delivery_date)
    seen_item_ids: set[str] = set()
    specs: list[TrackerInitSpec] = []

    for line in items:
        if not line.sales_order_item.strip():
            raise ValueError("销售订单行ID不能为空")
        if line.sales_order_item in seen_item_ids:
            raise ValueError(f"销售订单行ID重复: {line.sales_order_item}")
        seen_item_ids.add(line.sales_order_item)

        if not line.item_code.strip():
            raise ValueError(f"第 {line.idx} 行成品编码不能为空")
        if line.qty <= 0:
            raise ValueError(f"第 {line.idx} 行成品数量必须大于 0")

        effective_delivery_date = _coerce_date(line.delivery_date) or header_date
        if effective_delivery_date is None:
            raise ValueError(f"第 {line.idx} 行缺少交期")

        effective_factor = float(line.conversion_factor)
        if effective_factor <= 0:
            raise ValueError(f"第 {line.idx} 行单位换算系数必须大于 0")
        effective_stock_qty = (
            float(line.stock_qty)
            if line.stock_qty is not None and float(line.stock_qty) > 0
            else round(float(line.qty) * effective_factor, 6)
        )
        effective_stock_uom = (line.stock_uom or line.uom or "").strip()

        specs.append(
            TrackerInitSpec(
                sales_order=sales_order,
                sales_order_item=line.sales_order_item,
                so_item_idx=line.idx,
                customer=customer,
                item_code=line.item_code,
                item_name=line.item_name or line.item_code,
                qty=float(line.qty),
                uom=line.uom,
                stock_qty=effective_stock_qty,
                stock_uom=effective_stock_uom,
                conversion_factor=effective_factor,
                delivery_date=effective_delivery_date,
                current_stage=STAGE_PARALLEL_RD,
                spec_confirm_status=CONFIRM_PENDING,
                sample_confirm_status=CONFIRM_PENDING,
                material_release_status=RELEASE_NOT_STARTED,
                bom_review_status=BOM_NOT_STARTED,
                pricing_status=PRICING_NOT_STARTED,
                blocking_reason=INITIAL_BLOCKING_REASON,
                current_owner_roles=INITIAL_OWNER_ROLES,
                stage_entered_at=now,
                initial_history=HistoryEntrySpec(
                    event_time=now,
                    event_type="销售订单提交",
                    from_stage="",
                    to_stage=STAGE_PARALLEL_RD,
                    actor=actor,
                    actor_role=actor_role,
                    note="销售订单提交，自动创建销售订单行追踪记录",
                ),
            )
        )

    return specs


def build_cancel_transition(
    current_stage: str,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Return field updates and history row for cancelling an SO's tracker."""
    updates: dict[str, Any] = {
        "current_stage": STAGE_CANCELLED,
        "blocking_reason": "销售订单已取消",
        "current_owner_roles": "",
        "stage_entered_at": now,
    }
    history = HistoryEntrySpec(
        event_time=now,
        event_type="销售订单取消",
        from_stage=current_stage,
        to_stage=STAGE_CANCELLED,
        actor=actor,
        actor_role=actor_role,
        note="销售订单已取消，追踪流程终止",
    )
    return updates, history


def _split_csv(value: Any) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in str(value).split(",") if part.strip()]


def build_tracker_view_payload(
    tracker: Mapping[str, Any],
    history_rows: Sequence[Mapping[str, Any]],
    roles: Iterable[str],
    user: str | None = None,
) -> dict[str, Any]:
    """Assemble structured tracking view data and strip unauthorized purchasing amounts."""
    raw_payload: dict[str, Any] = {
        **dict(tracker),
        "parallel_confirmations": {
            "spec": {
                "status": tracker.get("spec_confirm_status") or CONFIRM_PENDING,
                "confirmed_by": tracker.get("spec_confirmed_by") or "",
                "confirmed_at": tracker.get("spec_confirmed_at"),
                "remark": tracker.get("spec_confirm_remark") or "",
            },
            "sample": {
                "status": tracker.get("sample_confirm_status") or CONFIRM_PENDING,
                "confirmed_by": tracker.get("sample_confirmed_by") or "",
                "confirmed_at": tracker.get("sample_confirmed_at"),
                "remark": tracker.get("sample_confirm_remark") or "",
            },
        },
        "material_release": {
            "status": tracker.get("material_release_status") or RELEASE_NOT_STARTED,
            "released_by": tracker.get("material_released_by") or "",
            "released_at": tracker.get("material_released_at"),
            "reject_reason": tracker.get("material_release_reject_reason") or "",
        },
        "linked_documents": {
            "sales_order": tracker.get("sales_order") or "",
            "sales_order_item": tracker.get("sales_order_item") or "",
            "bom": tracker.get("active_bom") or "",
            "material_request": tracker.get("material_request") or "",
            "purchase_orders": _split_csv(tracker.get("linked_purchase_orders")),
        },
        "history": [
            {
                "event_time": row.get("event_time"),
                "event_type": row.get("event_type") or "",
                "from_stage": row.get("from_stage") or "",
                "to_stage": row.get("to_stage") or "",
                "actor": row.get("actor") or "",
                "actor_role": row.get("actor_role") or "",
                "note": row.get("note") or "",
            }
            for row in history_rows
        ],
    }
    return strip_sensitive_purchasing_fields(raw_payload, roles=roles, user=user)
