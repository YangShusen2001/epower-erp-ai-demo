from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from epower_erp.rules.bom_review import (
    BOM_APPROVED,
    BOMItemSnapshot,
    aggregate_bom_items_per_unit,
)
from epower_erp.rules.rbac import ADMIN_ROLES, has_any_role
from epower_erp.rules.so_tracking import (
    PRICING_NOT_STARTED,
    STAGE_CANCELLED,
    STAGE_MATERIALS_READY,
    STAGE_PENDING_PO,
    STAGE_PENDING_PR,
    STAGE_PENDING_PRICING,
    STAGE_PO_COMPLETED,
    HistoryEntrySpec,
    coerce_date,
)

PRICING_PENDING = "待录入"
PRICING_READY = "已齐备"
PRICING_NOT_REQUIRED = "无需采购"

PLANNER_ROLES: frozenset[str] = frozenset({"计划员"}) | ADMIN_ROLES
SOURCING_ROLES: frozenset[str] = frozenset({"开发采购"}) | ADMIN_ROLES
BUYER_ROLES: frozenset[str] = frozenset({"执行采购"}) | ADMIN_ROLES


@dataclass(frozen=True)
class OpenPOLineInput:
    """Open submitted Purchase Order line contributing in-transit supply."""

    item_code: str
    remaining_stock_qty: float
    schedule_date: date | str | None
    purchase_order: str = ""
    purchase_order_item: str = ""


@dataclass(frozen=True)
class AllocatedPOLineSlice:
    """Portion of a specific Purchase Order Item allocated to an SO Line."""

    purchase_order: str
    purchase_order_item: str
    qty: float
    schedule_date: date | None = None


@dataclass(frozen=True)
class ExistingSupplyAllocation:
    """Prior active allocations held by other SO Lines for a single item."""

    allocated_stock_qty: float = 0.0
    allocated_po_by_item: Mapping[str, float] | None = None
    unassigned_allocated_po_qty: float = 0.0


@dataclass(frozen=True)
class InventorySupplyInput:
    """Aggregated native Bin stock and on-time/late open PO supply for an item."""

    item_code: str
    available_qty: float
    on_time_ordered_qty: float
    late_ordered_qty: float = 0.0
    total_ordered_qty: float = 0.0
    on_time_po_slices: tuple[AllocatedPOLineSlice, ...] = ()
    other_allocated_stock_qty: float = 0.0
    other_allocated_po_qty: float = 0.0


@dataclass(frozen=True)
class NetShortageLine:
    """Net shortage calculation line for a single BOM component item."""

    item_code: str
    item_name: str
    uom: str
    required_date: date
    gross_qty: float
    available_qty: float
    on_time_ordered_qty: float
    late_ordered_qty: float
    net_shortage: float
    allocated_stock_qty: float = 0.0
    allocated_on_time_po_qty: float = 0.0
    allocated_po_slices: tuple[AllocatedPOLineSlice, ...] = ()


@dataclass(frozen=True)
class NetShortagePlan:
    """Complete net shortage calculation result for an SO Line's approved BOM."""

    lines: tuple[NetShortageLine, ...]
    shortage_lines: tuple[NetShortageLine, ...]
    is_materials_ready: bool


def can_generate_pr(roles: Iterable[str], user: str | None = None) -> bool:
    """Return True if user holds 计划员 or admin role."""
    return has_any_role(roles, PLANNER_ROLES, user=user)


def can_record_purchase_pricing(roles: Iterable[str], user: str | None = None) -> bool:
    """Return True if user holds 开发采购 or admin role."""
    return has_any_role(roles, SOURCING_ROLES, user=user)


def can_execute_purchase_order(roles: Iterable[str], user: str | None = None) -> bool:
    """Return True if user holds 执行采购 or admin role."""
    return has_any_role(roles, BUYER_ROLES, user=user)


def validate_pr_generation_prerequisites(
    *,
    current_stage: str,
    bom_review_status: str,
    active_bom: str,
    bom_docstatus: int,
    existing_material_request: str,
) -> None:
    """Block PR generation unless tracker is at 待采购请购 with an approved submitted BOM."""
    if current_stage == STAGE_CANCELLED:
        raise ValueError("关联销售订单已取消，禁止生成采购请购单（PR）")
    if existing_material_request.strip():
        raise ValueError(
            f"当前订单行已生成采购请购单（PR）：{existing_material_request}，不可重复生成"
        )
    if not active_bom.strip() or bom_review_status != BOM_APPROVED or int(bom_docstatus) != 1:
        raise ValueError("关联物料清单（BOM）尚未审核通过，禁止生成采购请购单（PR）")
    if current_stage != STAGE_PENDING_PR:
        raise ValueError(
            f"当前阶段为「{current_stage}」，仅在「{STAGE_PENDING_PR}」阶段允许生成采购请购单（PR）"
        )


def resolve_required_date(
    planner_required_date: date | datetime | str | None,
    so_delivery_date: date | datetime | str | None,
) -> date:
    """Use planner-supplied required date when provided; otherwise fall back to SO delivery date."""
    resolved = coerce_date(planner_required_date) or coerce_date(so_delivery_date)
    if resolved is None:
        raise ValueError("请填写物料需用日或确保销售订单交期有效")
    return resolved


def summarize_on_time_supply(
    *,
    item_code: str,
    bin_actual_qty: float,
    bin_reserved_qty: float,
    bin_ordered_qty: float,
    open_po_lines: Sequence[OpenPOLineInput],
    required_date: date,
    existing_allocation: ExistingSupplyAllocation | None = None,
    has_po_breakdown: bool = False,
) -> InventorySupplyInput:
    """Compute unallocated available bin stock and FIFO on-time PO supply slices."""
    prior_stock = (
        max(0.0, float(existing_allocation.allocated_stock_qty))
        if existing_allocation
        else 0.0
    )
    prior_po_map = (
        dict(existing_allocation.allocated_po_by_item or {}) if existing_allocation else {}
    )
    prior_unassigned_po = (
        max(0.0, float(existing_allocation.unassigned_allocated_po_qty))
        if existing_allocation
        else 0.0
    )

    raw_available = max(0.0, round(float(bin_actual_qty) - float(bin_reserved_qty), 6))
    available_qty = max(0.0, round(raw_available - prior_stock, 6))

    on_time_slices: list[AllocatedPOLineSlice] = []
    if open_po_lines or has_po_breakdown:
        sorted_lines = sorted(
            open_po_lines,
            key=lambda ln: (
                coerce_date(ln.schedule_date) or date.max,
                str(ln.purchase_order or ""),
                str(ln.purchase_order_item or ""),
            ),
        )
        on_time_po = 0.0
        late_po = 0.0
        other_po_used = 0.0
        remaining_unassigned = prior_unassigned_po
        for line in sorted_lines:
            qty = max(0.0, float(line.remaining_stock_qty))
            if qty <= 0:
                continue
            poi_key = str(line.purchase_order_item or "").strip()
            line_prior = max(0.0, float(prior_po_map.get(poi_key, 0.0))) if poi_key else 0.0
            if line_prior > 0:
                deducted = min(qty, line_prior)
                qty = round(qty - deducted, 6)
                other_po_used += deducted
            if qty > 0 and remaining_unassigned > 0:
                deducted = min(qty, remaining_unassigned)
                qty = round(qty - deducted, 6)
                remaining_unassigned = round(remaining_unassigned - deducted, 6)
                other_po_used += deducted
            if qty <= 0:
                continue

            line_date = coerce_date(line.schedule_date)
            if line_date is not None and line_date <= required_date:
                on_time_po += qty
                on_time_slices.append(
                    AllocatedPOLineSlice(
                        purchase_order=str(line.purchase_order or ""),
                        purchase_order_item=poi_key,
                        qty=round(qty, 6),
                        schedule_date=line_date,
                    )
                )
            else:
                late_po += qty
        # Receipts move reserved units from open PO balances into Bin.
        received_reserved = max(0.0, sum(prior_po_map.values()) - other_po_used
                                + prior_unassigned_po - remaining_unassigned)
        prior_stock += received_reserved
        available_qty = max(0.0, round(raw_available - prior_stock, 6))
        on_time_ordered_qty = round(on_time_po, 6)
        late_ordered_qty = round(late_po, 6)
        total_ordered_qty = round(on_time_po + late_po, 6)
        total_other_po = round(other_po_used, 6)
    else:
        raw_ordered = max(0.0, round(float(bin_ordered_qty), 6))
        on_time_ordered_qty = max(0.0, round(raw_ordered - prior_unassigned_po, 6))
        late_ordered_qty = 0.0
        total_ordered_qty = on_time_ordered_qty
        total_other_po = round(min(raw_ordered, prior_unassigned_po), 6)

    return InventorySupplyInput(
        item_code=item_code,
        available_qty=available_qty,
        on_time_ordered_qty=on_time_ordered_qty,
        late_ordered_qty=late_ordered_qty,
        total_ordered_qty=total_ordered_qty,
        on_time_po_slices=tuple(on_time_slices),
        other_allocated_stock_qty=round(min(raw_available, prior_stock), 6),
        other_allocated_po_qty=total_other_po,
    )


def resolve_so_stock_qty(
    *,
    so_qty: float,
    conversion_factor: float = 1.0,
    stock_qty: float | None = None,
) -> float:
    """Resolve finished-good SO Line quantity into stock UOM quantity."""
    qty_val = float(so_qty)
    if qty_val <= 0:
        raise ValueError("销售订单行数量必须大于 0")
    if stock_qty is not None:
        stock_val = float(stock_qty)
        if stock_val <= 0:
            raise ValueError("销售订单行库存单位数量必须大于 0")
        return round(stock_val, 6)
    factor = float(conversion_factor)
    if factor <= 0:
        raise ValueError("销售订单行单位换算系数必须大于 0")
    return round(qty_val * factor, 6)


def compute_net_shortage_plan(
    *,
    so_qty: float,
    bom_qty: float,
    bom_items: Sequence[BOMItemSnapshot],
    supplies_by_item: Mapping[str, InventorySupplyInput],
    required_date: date,
    item_required_dates: Mapping[str, date | str] | None = None,
    so_conversion_factor: float = 1.0,
    so_stock_qty: float | None = None,
    bom_conversion_factor: float = 1.0,
) -> NetShortagePlan:
    """Calculate max(0, gross_qty - available_qty - on_time_ordered_qty) in stock UOM."""
    effective_so_stock_qty = resolve_so_stock_qty(
        so_qty=float(so_qty),
        conversion_factor=float(so_conversion_factor),
        stock_qty=so_stock_qty,
    )
    bom_factor = float(bom_conversion_factor)
    if float(bom_qty) <= 0 or bom_factor <= 0:
        raise ValueError("物料清单（BOM）产出数量及换算系数必须大于 0")
    effective_bom_stock_qty = round(float(bom_qty) * bom_factor, 6)
    if not bom_items:
        raise ValueError("物料清单（BOM）缺少子物料明细，无法核算净缺口")

    per_unit_map = aggregate_bom_items_per_unit(bom_items, bom_qty=effective_bom_stock_qty)
    lines: list[NetShortageLine] = []
    override_dates = item_required_dates or {}

    for code in sorted(per_unit_map):
        comp = per_unit_map[code]
        gross_qty = round(float(comp.qty) * effective_so_stock_qty, 6)
        line_req_date = resolve_required_date(override_dates.get(code), required_date)
        supply = supplies_by_item.get(
            code,
            InventorySupplyInput(item_code=code, available_qty=0.0, on_time_ordered_qty=0.0),
        )
        available_qty = max(0.0, round(float(supply.available_qty), 6))
        on_time_qty = max(0.0, round(float(supply.on_time_ordered_qty), 6))
        late_qty = max(0.0, round(float(supply.late_ordered_qty), 6))

        allocated_stock_qty = round(min(gross_qty, available_qty), 6)
        remaining_after_stock = max(0.0, round(gross_qty - allocated_stock_qty, 6))
        allocated_on_time_po_qty = round(min(remaining_after_stock, on_time_qty), 6)

        allocated_slices: list[AllocatedPOLineSlice] = []
        if allocated_on_time_po_qty > 0 and supply.on_time_po_slices:
            need_from_po = allocated_on_time_po_qty
            for sl in supply.on_time_po_slices:
                if need_from_po <= 1e-9:
                    break
                take = round(min(need_from_po, float(sl.qty)), 6)
                if take > 0:
                    allocated_slices.append(
                        AllocatedPOLineSlice(
                            purchase_order=sl.purchase_order,
                            purchase_order_item=sl.purchase_order_item,
                            qty=take,
                            schedule_date=sl.schedule_date,
                        )
                    )
                    need_from_po = round(need_from_po - take, 6)

        net_shortage = max(0.0, round(gross_qty - available_qty - on_time_qty, 6))
        lines.append(
            NetShortageLine(
                item_code=code,
                item_name=comp.item_name or code,
                uom=comp.stock_uom or comp.uom,
                required_date=line_req_date,
                gross_qty=gross_qty,
                available_qty=available_qty,
                on_time_ordered_qty=on_time_qty,
                late_ordered_qty=late_qty,
                net_shortage=net_shortage,
                allocated_stock_qty=allocated_stock_qty,
                allocated_on_time_po_qty=allocated_on_time_po_qty,
                allocated_po_slices=tuple(allocated_slices),
            )
        )

    shortage_lines = tuple(line for line in lines if line.net_shortage > 0)
    return NetShortagePlan(
        lines=tuple(lines),
        shortage_lines=shortage_lines,
        is_materials_ready=len(shortage_lines) == 0,
    )


@dataclass(frozen=True)
class PRLinePricingState:
    """Current pricing and supplier assignment state of a Material Request Item."""

    material_request_item: str
    item_code: str
    item_name: str
    qty: float
    uom: str
    schedule_date: date
    warehouse: str
    designated_supplier: str
    confirmed_rate: float | None
    active_item_price_rate: float | None
    material_request: str = ""
    tracker_name: str = ""


@dataclass(frozen=True)
class PricingViolation:
    """Missing supplier or missing valid purchase price on a PR line."""

    item_code: str
    item_name: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class PricingReadinessResult:
    """Aggregate readiness evaluation across PR shortage lines."""

    is_ready: bool
    missing_count: int
    violations: tuple[PricingViolation, ...]
    blocking_reason: str


@dataclass(frozen=True)
class PlannedPurchaseOrderItem:
    """Single PR item mapped into a supplier-grouped Purchase Order."""

    tracker_name: str
    material_request: str
    material_request_item: str
    item_code: str
    item_name: str
    qty: float
    uom: str
    rate: float
    schedule_date: date
    warehouse: str


@dataclass(frozen=True)
class PlannedPurchaseOrder:
    """Purchase Order draft plan grouped for a single supplier."""

    supplier: str
    schedule_date: date
    items: tuple[PlannedPurchaseOrderItem, ...]
    estimated_total: float


def validate_pricing_entry(
    *,
    item_code: str,
    pr_item_codes: Iterable[str],
    unit_price: float | None,
    supplier: str,
    current_stage: str,
) -> tuple[float, str]:
    """Validate sourcing unit price & supplier for a PR shortage item."""
    if current_stage not in (STAGE_PENDING_PRICING, STAGE_PENDING_PO):
        raise ValueError(
            f"当前阶段为「{current_stage}」，仅在「{STAGE_PENDING_PRICING}」或「{STAGE_PENDING_PO}」阶段允许录入采购单价"
        )
    cleaned_code = item_code.strip()
    allowed_codes = {code.strip() for code in pr_item_codes if code.strip()}
    if not cleaned_code or cleaned_code not in allowed_codes:
        raise ValueError(f"物料 {cleaned_code or '（空）'} 不在当前采购请购单（PR）缺口请购清单中")
    if unit_price is None or isinstance(unit_price, bool):
        raise ValueError(f"物料 {cleaned_code} 必须录入大于 0 的有效采购单价")
    numeric_price = float(unit_price)
    if numeric_price <= 0:
        raise ValueError(f"物料 {cleaned_code} 的采购单价必须大于 0")
    cleaned_supplier = supplier.strip()
    if not cleaned_supplier:
        raise ValueError(f"物料 {cleaned_code} 必须指定供应商")
    return round(numeric_price, 6), cleaned_supplier


def evaluate_pr_pricing_readiness(pr_lines: Sequence[PRLinePricingState]) -> PricingReadinessResult:
    """Check that every PR line has both a designated supplier and a valid buying Item Price."""
    if not pr_lines:
        return PricingReadinessResult(
            is_ready=False,
            missing_count=0,
            violations=(),
            blocking_reason="采购请购单缺少有效请购明细行，无法执行采购",
        )

    violations: list[PricingViolation] = []
    reason_parts: list[str] = []
    for line in pr_lines:
        reasons: list[str] = []
        if not line.designated_supplier.strip():
            reasons.append("未指定供应商")
        confirmed_ok = line.confirmed_rate is not None and float(line.confirmed_rate) > 0
        price_list_ok = (
            line.active_item_price_rate is not None and float(line.active_item_price_rate) > 0
        )
        if not (confirmed_ok and price_list_ok):
            reasons.append("缺少有效采购单价")
        if reasons:
            violations.append(
                PricingViolation(
                    item_code=line.item_code,
                    item_name=line.item_name or line.item_code,
                    reasons=tuple(reasons),
                )
            )
            reason_parts.append(f"{line.item_code}：{'、'.join(reasons)}")

    if violations:
        return PricingReadinessResult(
            is_ready=False,
            missing_count=len(violations),
            violations=tuple(violations),
            blocking_reason="禁止执行采购：" + "；".join(reason_parts),
        )

    return PricingReadinessResult(
        is_ready=True,
        missing_count=0,
        violations=(),
        blocking_reason="",
    )


def validate_pr_ready_for_po(pr_lines: Sequence[PRLinePricingState]) -> None:
    """Hard gate: raise ValueError if any PR line lacks supplier or valid purchase price."""
    readiness = evaluate_pr_pricing_readiness(pr_lines)
    if not readiness.is_ready:
        raise ValueError(readiness.blocking_reason)


def plan_purchase_orders_by_supplier(
    pr_lines: Sequence[PRLinePricingState],
) -> tuple[PlannedPurchaseOrder, ...]:
    """Group validated PR lines by designated supplier into deterministic PO draft plans."""
    validate_pr_ready_for_po(pr_lines)
    grouped: dict[str, list[PlannedPurchaseOrderItem]] = {}

    for line in pr_lines:
        if float(line.qty) <= 0:
            raise ValueError(f"物料 {line.item_code} 请购数量必须大于 0")
        supplier = line.designated_supplier.strip()
        rate = round(float(line.confirmed_rate or line.active_item_price_rate or 0.0), 6)
        item = PlannedPurchaseOrderItem(
            tracker_name=line.tracker_name,
            material_request=line.material_request,
            material_request_item=line.material_request_item,
            item_code=line.item_code,
            item_name=line.item_name or line.item_code,
            qty=float(line.qty),
            uom=line.uom,
            rate=rate,
            schedule_date=line.schedule_date,
            warehouse=line.warehouse,
        )
        grouped.setdefault(supplier, []).append(item)

    plans: list[PlannedPurchaseOrder] = []
    for supplier, items in grouped.items():
        earliest_date = min(item.schedule_date for item in items)
        estimated_total = round(sum(item.qty * item.rate for item in items), 6)
        plans.append(
            PlannedPurchaseOrder(
                supplier=supplier,
                schedule_date=earliest_date,
                items=tuple(items),
                estimated_total=estimated_total,
            )
        )
    return tuple(plans)


def _merge_ordered_unique(existing: Iterable[str], added: Iterable[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for raw in (*existing, *added):
        cleaned = str(raw).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            merged.append(cleaned)
    return merged


def build_materials_ready_tracker_update(
    *,
    current_stage: str,
    bom_name: str,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Transition tracker directly to 齐料完成 when all BOM items have zero net shortage."""
    updates: dict[str, Any] = {
        "current_stage": STAGE_MATERIALS_READY,
        "pricing_status": PRICING_NOT_REQUIRED,
        "blocking_reason": "",
        "current_owner_roles": "",
        "stage_entered_at": now,
    }
    history = HistoryEntrySpec(
        event_time=now,
        event_type="齐料完成",
        from_stage=current_stage,
        to_stage=STAGE_MATERIALS_READY,
        actor=actor,
        actor_role=actor_role,
        note=f"依据 BOM {bom_name} 核算净缺口全部为 0，自动标记齐料完成，无需请购",
    )
    return updates, history


def build_pr_created_tracker_update(
    *,
    current_stage: str,
    material_request: str,
    required_date: date,
    shortage_count: int,
    blocking_reason: str,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Transition tracker to 待单价录入 after Material Request creation."""
    updates: dict[str, Any] = {
        "current_stage": STAGE_PENDING_PRICING,
        "material_request": material_request,
        "pricing_status": PRICING_PENDING,
        "current_owner_roles": "开发采购",
        "blocking_reason": blocking_reason
        or f"等待开发采购录入 {shortage_count} 项缺口物料单价与供应商",
        "stage_entered_at": now,
    }
    history = HistoryEntrySpec(
        event_time=now,
        event_type="生成采购请购单（PR）",
        from_stage=current_stage,
        to_stage=STAGE_PENDING_PRICING,
        actor=actor,
        actor_role=actor_role,
        note=(
            f"生成采购请购单 {material_request}（共 {shortage_count} 项缺口物料，"
            f"需用日 {required_date.isoformat()}）"
        ),
    )
    return updates, history


def build_pricing_updated_tracker_update(
    *,
    current_stage: str,
    readiness: PricingReadinessResult,
    updated_items_summary: str,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Update tracker pricing status and advance to 待执行采购 once all PR items are priced."""
    if readiness.is_ready:
        to_stage = STAGE_PENDING_PO
        updates: dict[str, Any] = {
            "current_stage": to_stage,
            "pricing_status": PRICING_READY,
            "current_owner_roles": "执行采购",
            "blocking_reason": "单价录入已齐备，等待执行采购生成并提交采购订单（PO）",
            "stage_entered_at": now,
        }
        event_type = "采购单价录入齐备"
    else:
        to_stage = STAGE_PENDING_PRICING
        updates = {
            "current_stage": to_stage,
            "pricing_status": PRICING_PENDING,
            "current_owner_roles": "开发采购",
            "blocking_reason": readiness.blocking_reason,
        }
        event_type = "更新采购单价"

    history = HistoryEntrySpec(
        event_time=now,
        event_type=event_type,
        from_stage=current_stage,
        to_stage=to_stage,
        actor=actor,
        actor_role=actor_role,
        note=updated_items_summary or event_type,
    )
    return updates, history


def build_po_gate_blocked_tracker_update(
    *,
    current_stage: str,
    blocking_reason: str,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Record explicit blocking reason and audit row when PO execution is hard-blocked."""
    updates: dict[str, Any] = {"blocking_reason": blocking_reason}
    history = HistoryEntrySpec(
        event_time=now,
        event_type="执行采购拦截",
        from_stage=current_stage,
        to_stage=current_stage,
        actor=actor,
        actor_role=actor_role,
        note=blocking_reason,
    )
    return updates, history


def build_po_drafts_created_tracker_update(
    *,
    current_stage: str,
    existing_pos: Iterable[str],
    new_pos: Iterable[str],
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Link newly split/merged draft Purchase Orders onto SO Line Tracker."""
    all_pos = _merge_ordered_unique(existing_pos, new_pos)
    new_list = _merge_ordered_unique([], new_pos)
    updates: dict[str, Any] = {
        "current_stage": STAGE_PENDING_PO,
        "current_owner_roles": "执行采购",
        "linked_purchase_orders": ", ".join(all_pos),
        "blocking_reason": (
            f"已按供应商生成采购订单草稿（{', '.join(all_pos)}），"
            "等待执行采购核对并正式提交"
        ),
    }
    history = HistoryEntrySpec(
        event_time=now,
        event_type="按供应商拆单生成PO草稿",
        from_stage=current_stage,
        to_stage=STAGE_PENDING_PO,
        actor=actor,
        actor_role=actor_role,
        note=f"生成采购订单草稿：{', '.join(new_list)}",
    )
    return updates, history


def build_po_submitted_tracker_update(
    *,
    current_stage: str,
    all_linked_pos: Iterable[str],
    remaining_draft_pos: Iterable[str],
    submitted_po: str,
    all_pr_lines_covered: bool,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Complete procurement once all PR lines are covered and no draft PO remains."""
    linked_list = _merge_ordered_unique(all_linked_pos, [submitted_po])
    draft_list = _merge_ordered_unique([], remaining_draft_pos)
    linked_csv = ", ".join(linked_list)

    if all_pr_lines_covered and not draft_list:
        updates: dict[str, Any] = {
            "current_stage": STAGE_PO_COMPLETED,
            "linked_purchase_orders": linked_csv,
            "blocking_reason": "",
            "current_owner_roles": "",
            "stage_entered_at": now,
        }
        to_stage = STAGE_PO_COMPLETED
        note = f"采购订单 {submitted_po} 已正式提交，全部关联 PO（{linked_csv}）采购完成"
    else:
        pending_parts: list[str] = []
        if draft_list:
            pending_parts.append(f"尚有待提交采购订单草稿：{', '.join(draft_list)}")
        if not all_pr_lines_covered:
            pending_parts.append("尚有请购行未覆盖正式采购订单")
        updates = {
            "current_stage": STAGE_PENDING_PO,
            "linked_purchase_orders": linked_csv,
            "current_owner_roles": "执行采购",
            "blocking_reason": "；".join(pending_parts) or "等待执行采购完成剩余采购订单提交",
        }
        to_stage = STAGE_PENDING_PO
        note = f"采购订单 {submitted_po} 已正式提交；{updates['blocking_reason']}"

    history = HistoryEntrySpec(
        event_time=now,
        event_type="采购订单正式提交",
        from_stage=current_stage,
        to_stage=to_stage,
        actor=actor,
        actor_role=actor_role,
        note=note,
    )
    return updates, history


def build_po_cancelled_tracker_update(
    *,
    current_stage: str,
    remaining_pos: Iterable[str],
    remaining_draft_pos: Iterable[str],
    cancelled_po: str,
    all_pr_lines_covered: bool,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Update linked PO list and revert 采购完成 -> 待执行采购 when a linked PO is cancelled."""
    remaining_list = [
        po for po in _merge_ordered_unique([], remaining_pos) if po != cancelled_po.strip()
    ]
    draft_list = [
        po for po in _merge_ordered_unique([], remaining_draft_pos) if po != cancelled_po.strip()
    ]
    linked_csv = ", ".join(remaining_list)

    if current_stage == STAGE_CANCELLED:
        updates: dict[str, Any] = {
            "current_stage": STAGE_CANCELLED,
            "linked_purchase_orders": linked_csv,
        }
        to_stage = STAGE_CANCELLED
        note = f"关联采购订单 {cancelled_po} 已取消，已从追踪单移除"
    elif all_pr_lines_covered and not draft_list and remaining_list:
        updates = {
            "current_stage": STAGE_PO_COMPLETED,
            "linked_purchase_orders": linked_csv,
            "blocking_reason": "",
            "current_owner_roles": "",
        }
        to_stage = STAGE_PO_COMPLETED
        note = (
            f"关联采购订单 {cancelled_po} 已取消；"
            f"其余正式采购订单（{linked_csv}）仍完整覆盖请购需求"
        )
    else:
        reason_parts = [f"关联采购订单 {cancelled_po} 已取消"]
        if draft_list:
            reason_parts.append(f"尚有待提交采购订单草稿：{', '.join(draft_list)}")
        if not all_pr_lines_covered:
            reason_parts.append("尚有请购行未覆盖采购订单，请重新拆单或补充下单")
        blocking_reason = "；".join(reason_parts)
        updates = {
            "current_stage": STAGE_PENDING_PO,
            "linked_purchase_orders": linked_csv,
            "current_owner_roles": "执行采购",
            "blocking_reason": blocking_reason,
        }
        if current_stage != STAGE_PENDING_PO:
            updates["stage_entered_at"] = now
        to_stage = STAGE_PENDING_PO
        note = blocking_reason

    history = HistoryEntrySpec(
        event_time=now,
        event_type="采购订单取消",
        from_stage=current_stage,
        to_stage=to_stage,
        actor=actor,
        actor_role=actor_role,
        note=note,
    )
    return updates, history


def build_mr_cancelled_tracker_update(
    *,
    current_stage: str,
    cancelled_mr: str,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Revert tracker to 待采购请购 when its active Material Request is cancelled."""
    if current_stage == STAGE_CANCELLED:
        updates: dict[str, Any] = {"material_request": ""}
        to_stage = STAGE_CANCELLED
        note = f"关联采购请购单 {cancelled_mr} 已取消"
    else:
        to_stage = STAGE_PENDING_PR
        note = f"采购请购单 {cancelled_mr} 已取消，已释放库存/在途占用并退回待采购请购"
        updates = {
            "current_stage": STAGE_PENDING_PR,
            "material_request": "",
            "pricing_status": PRICING_NOT_STARTED,
            "current_owner_roles": "计划员",
            "blocking_reason": "采购请购单已取消，请重新核算净缺口并生成 PR",
            "stage_entered_at": now,
        }

    history = HistoryEntrySpec(
        event_time=now,
        event_type="采购请购单取消",
        from_stage=current_stage,
        to_stage=to_stage,
        actor=actor,
        actor_role=actor_role,
        note=note,
    )
    return updates, history
