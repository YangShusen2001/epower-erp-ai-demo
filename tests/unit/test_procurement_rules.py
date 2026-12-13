from __future__ import annotations

from datetime import date, datetime

import pytest
from epower_erp.rules.bom_review import BOM_APPROVED, BOM_DRAFT, BOM_PENDING_REVIEW, BOMItemSnapshot
from epower_erp.rules.procurement import (
    PRICING_NOT_REQUIRED,
    PRICING_PENDING,
    PRICING_READY,
    AllocatedPOLineSlice,
    ExistingSupplyAllocation,
    InventorySupplyInput,
    OpenPOLineInput,
    PRLinePricingState,
    build_materials_ready_tracker_update,
    build_mr_cancelled_tracker_update,
    build_po_cancelled_tracker_update,
    build_po_drafts_created_tracker_update,
    build_po_gate_blocked_tracker_update,
    build_po_submitted_tracker_update,
    build_pr_created_tracker_update,
    build_pricing_updated_tracker_update,
    can_execute_purchase_order,
    can_generate_pr,
    can_record_purchase_pricing,
    compute_net_shortage_plan,
    evaluate_pr_pricing_readiness,
    plan_purchase_orders_by_supplier,
    resolve_required_date,
    resolve_so_stock_qty,
    summarize_on_time_supply,
    validate_pr_generation_prerequisites,
    validate_pr_ready_for_po,
    validate_pricing_entry,
)
from epower_erp.rules.so_tracking import (
    STAGE_CANCELLED,
    STAGE_MATERIALS_READY,
    STAGE_PENDING_BOM,
    STAGE_PENDING_PO,
    STAGE_PENDING_PR,
    STAGE_PENDING_PRICING,
    STAGE_PO_COMPLETED,
)


def test_procurement_role_guards() -> None:
    assert can_generate_pr(["计划员"], user="planner@epower.local") is True
    assert can_generate_pr(["开发采购"], user="sourcing@epower.local") is False
    assert can_generate_pr(["执行采购"], user="buyer@epower.local") is False
    assert can_generate_pr([], user="Administrator") is True

    assert can_record_purchase_pricing(["开发采购"], user="sourcing@epower.local") is True
    assert can_record_purchase_pricing(["执行采购"], user="buyer@epower.local") is False
    assert can_record_purchase_pricing(["计划员"], user="planner@epower.local") is False
    assert can_record_purchase_pricing(["System Manager"], user="mgr@epower.local") is True

    assert can_execute_purchase_order(["执行采购"], user="buyer@epower.local") is True
    assert can_execute_purchase_order(["开发采购"], user="sourcing@epower.local") is False
    assert can_execute_purchase_order(["计划员"], user="planner@epower.local") is False
    assert can_execute_purchase_order([], user="Guest") is False


def test_pr_generation_gate_and_required_date_resolution() -> None:
    # Unapproved or missing BOM must be blocked
    for bad_stage, status, bom, docstatus in (
        (STAGE_PENDING_BOM, BOM_DRAFT, "BOM-001", 0),
        (STAGE_PENDING_BOM, BOM_PENDING_REVIEW, "BOM-001", 0),
        (STAGE_PENDING_PR, BOM_DRAFT, "BOM-001", 0),
        (STAGE_PENDING_PR, BOM_APPROVED, "", 0),
        (STAGE_PENDING_PR, BOM_APPROVED, "BOM-001", 0),
    ):
        with pytest.raises(ValueError, match="BOM"):
            validate_pr_generation_prerequisites(
                current_stage=bad_stage,
                bom_review_status=status,
                active_bom=bom,
                bom_docstatus=docstatus,
                existing_material_request="",
            )

    with pytest.raises(ValueError, match="已取消"):
        validate_pr_generation_prerequisites(
            current_stage=STAGE_CANCELLED,
            bom_review_status=BOM_APPROVED,
            active_bom="BOM-001",
            bom_docstatus=1,
            existing_material_request="",
        )

    with pytest.raises(ValueError, match="不可重复生成"):
        validate_pr_generation_prerequisites(
            current_stage=STAGE_PENDING_PR,
            bom_review_status=BOM_APPROVED,
            active_bom="BOM-001",
            bom_docstatus=1,
            existing_material_request="MAT-MR-2026-0001",
        )

    validate_pr_generation_prerequisites(
        current_stage=STAGE_PENDING_PR,
        bom_review_status=BOM_APPROVED,
        active_bom="BOM-001",
        bom_docstatus=1,
        existing_material_request="",
    )

    # Required date defaults to SO delivery_date when planner date omitted
    assert resolve_required_date(None, "2026-12-25") == date(2026, 12, 25)
    assert resolve_required_date("  ", date(2026, 12, 25)) == date(2026, 12, 25)
    assert resolve_required_date("2026-12-20", date(2026, 12, 25)) == date(2026, 12, 20)
    with pytest.raises(ValueError, match="需用日"):
        resolve_required_date("", None)


def test_net_shortage_formula_on_time_supply_and_materials_ready_short_circuit() -> None:
    req_date = date(2026, 12, 25)

    # On-time PO (<= req_date) counts; late PO (> req_date) does NOT count; reserved qty deducted
    supply_steel = summarize_on_time_supply(
        item_code="RM-STEEL",
        bin_actual_qty=30.0,
        bin_reserved_qty=5.0,
        bin_ordered_qty=40.0,
        open_po_lines=[
            OpenPOLineInput("RM-STEEL", 15.0, date(2026, 12, 24)),
            OpenPOLineInput("RM-STEEL", 25.0, date(2026, 12, 29)),
        ],
        required_date=req_date,
    )
    assert supply_steel.available_qty == 25.0
    assert supply_steel.on_time_ordered_qty == 15.0
    assert supply_steel.late_ordered_qty == 25.0
    assert supply_steel.total_ordered_qty == 40.0

    # Without open PO line breakdown, bin_ordered_qty is treated as on-time ordered qty
    supply_screw = summarize_on_time_supply(
        item_code="RM-SCREW",
        bin_actual_qty=120.0,
        bin_reserved_qty=0.0,
        bin_ordered_qty=80.0,
        open_po_lines=[],
        required_date=req_date,
    )
    assert supply_screw.available_qty == 120.0
    assert supply_screw.on_time_ordered_qty == 80.0

    # BOM batch qty=10: RM-STEEL 20/10=2/unit -> 100; RM-SCREW 4 盒 (factor 10 -> 4/unit) -> 200
    bom_items = [
        BOMItemSnapshot(
            "RM-STEEL",
            "304不锈钢板",
            20.0,
            "Kg",
            conversion_factor=1.0,
            stock_qty=20.0,
            stock_uom="Kg",
        ),
        BOMItemSnapshot(
            "RM-SCREW",
            "M4螺丝",
            4.0,
            "盒",
            conversion_factor=10.0,
            stock_qty=40.0,
            stock_uom="Nos",
        ),
    ]
    plan = compute_net_shortage_plan(
        so_qty=50.0,
        bom_qty=10.0,
        bom_items=bom_items,
        supplies_by_item={"RM-STEEL": supply_steel, "RM-SCREW": supply_screw},
        required_date=req_date,
        item_required_dates={"RM-STEEL": "2026-12-22"},
    )
    assert plan.is_materials_ready is False
    assert len(plan.lines) == 2
    assert len(plan.shortage_lines) == 1

    steel_line = plan.shortage_lines[0]
    assert steel_line.item_code == "RM-STEEL"
    assert steel_line.required_date == date(2026, 12, 22)
    assert steel_line.gross_qty == 100.0
    assert steel_line.available_qty == 25.0
    assert steel_line.on_time_ordered_qty == 15.0
    assert steel_line.late_ordered_qty == 25.0
    assert steel_line.net_shortage == 60.0  # max(0, 100 - 25 - 15)

    screw_line = next(line for line in plan.lines if line.item_code == "RM-SCREW")
    assert screw_line.gross_qty == 200.0
    assert screw_line.net_shortage == 0.0  # excluded from shortage_lines

    # When all items have net_shortage == 0 -> is_materials_ready True and empty shortage_lines
    ready_plan = compute_net_shortage_plan(
        so_qty=50.0,
        bom_qty=10.0,
        bom_items=bom_items,
        supplies_by_item={
            "RM-STEEL": InventorySupplyInput(
                "RM-STEEL", available_qty=90.0, on_time_ordered_qty=20.0
            ),
            "RM-SCREW": supply_screw,
        },
        required_date=req_date,
    )
    assert ready_plan.is_materials_ready is True
    assert ready_plan.shortage_lines == ()


def test_pricing_entry_readiness_hard_po_gate_and_supplier_split() -> None:
    with pytest.raises(ValueError, match="阶段"):
        validate_pricing_entry(
            item_code="RM-STEEL",
            pr_item_codes=["RM-STEEL"],
            unit_price=12.5,
            supplier="SUP-A",
            current_stage=STAGE_PENDING_PR,
        )

    with pytest.raises(ValueError, match="缺口请购清单"):
        validate_pricing_entry(
            item_code="RM-NUT",
            pr_item_codes=["RM-STEEL"],
            unit_price=12.5,
            supplier="SUP-A",
            current_stage=STAGE_PENDING_PRICING,
        )

    for bad_price in (None, 0, -3.5):
        with pytest.raises(ValueError, match="单价"):
            validate_pricing_entry(
                item_code="RM-STEEL",
                pr_item_codes=["RM-STEEL"],
                unit_price=bad_price,
                supplier="SUP-A",
                current_stage=STAGE_PENDING_PRICING,
            )

    with pytest.raises(ValueError, match="供应商"):
        validate_pricing_entry(
            item_code="RM-STEEL",
            pr_item_codes=["RM-STEEL"],
            unit_price=12.5,
            supplier="  ",
            current_stage=STAGE_PENDING_PRICING,
        )

    rate, sup = validate_pricing_entry(
        item_code="RM-STEEL",
        pr_item_codes=["RM-STEEL", "RM-SCREW"],
        unit_price=12.5,
        supplier=" SUP-A ",
        current_stage=STAGE_PENDING_PRICING,
    )
    assert rate == 12.5
    assert sup == "SUP-A"

    # Empty PR lines cannot convert to PO
    empty_res = evaluate_pr_pricing_readiness([])
    assert empty_res.is_ready is False
    with pytest.raises(ValueError, match="缺少有效请购明细"):
        validate_pr_ready_for_po([])

    # Missing supplier or missing Item Price must hard-block PO
    incomplete_lines = [
        PRLinePricingState(
            material_request_item="MRI-1",
            item_code="RM-STEEL",
            item_name="304不锈钢板",
            qty=60.0,
            uom="Kg",
            schedule_date=date(2026, 12, 22),
            warehouse="Stores - ETM",
            designated_supplier="SUP-A",
            confirmed_rate=18.0,
            active_item_price_rate=None,
            material_request="MR-001",
            tracker_name="SOLT-1",
        ),
        PRLinePricingState(
            material_request_item="MRI-2",
            item_code="RM-SCREW",
            item_name="M4螺丝",
            qty=100.0,
            uom="Nos",
            schedule_date=date(2026, 12, 25),
            warehouse="Stores - ETM",
            designated_supplier="",
            confirmed_rate=None,
            active_item_price_rate=None,
            material_request="MR-001",
            tracker_name="SOLT-1",
        ),
    ]
    readiness = evaluate_pr_pricing_readiness(incomplete_lines)
    assert readiness.is_ready is False
    assert readiness.missing_count == 2
    assert "RM-STEEL" in readiness.blocking_reason
    assert "缺少有效采购单价" in readiness.blocking_reason
    assert "RM-SCREW" in readiness.blocking_reason
    assert "未指定供应商" in readiness.blocking_reason
    with pytest.raises(ValueError, match="未指定供应商"):
        validate_pr_ready_for_po(incomplete_lines)

    # Complete lines split/merge deterministically by supplier (preserving first-seen order)
    ready_lines = [
        PRLinePricingState(
            material_request_item="MRI-1",
            item_code="RM-STEEL",
            item_name="304不锈钢板",
            qty=60.0,
            uom="Kg",
            schedule_date=date(2026, 12, 25),
            warehouse="Stores - ETM",
            designated_supplier="SUP-A",
            confirmed_rate=18.0,
            active_item_price_rate=18.0,
            material_request="MR-001",
            tracker_name="SOLT-1",
        ),
        PRLinePricingState(
            material_request_item="MRI-2",
            item_code="RM-SCREW",
            item_name="M4螺丝",
            qty=100.0,
            uom="Nos",
            schedule_date=date(2026, 12, 24),
            warehouse="Stores - ETM",
            designated_supplier="SUP-B",
            confirmed_rate=0.5,
            active_item_price_rate=0.5,
            material_request="MR-001",
            tracker_name="SOLT-1",
        ),
        PRLinePricingState(
            material_request_item="MRI-3",
            item_code="RM-NUT",
            item_name="防松螺母",
            qty=50.0,
            uom="Nos",
            schedule_date=date(2026, 12, 20),
            warehouse="Stores - ETM",
            designated_supplier="SUP-A",
            confirmed_rate=1.2,
            active_item_price_rate=1.2,
            material_request="MR-002",
            tracker_name="SOLT-2",
        ),
    ]
    planned_pos = plan_purchase_orders_by_supplier(ready_lines)
    assert len(planned_pos) == 2
    assert planned_pos[0].supplier == "SUP-A"
    assert planned_pos[0].schedule_date == date(2026, 12, 20)
    assert [item.item_code for item in planned_pos[0].items] == ["RM-STEEL", "RM-NUT"]
    assert planned_pos[0].estimated_total == 1140.0  # 60*18 + 50*1.2

    assert planned_pos[1].supplier == "SUP-B"
    assert planned_pos[1].schedule_date == date(2026, 12, 24)
    assert [item.item_code for item in planned_pos[1].items] == ["RM-SCREW"]
    assert planned_pos[1].estimated_total == 50.0


def test_procurement_tracker_transition_builders() -> None:
    now = datetime(2026, 12, 13, 19, 30, 0)

    ready_upd, ready_hist = build_materials_ready_tracker_update(
        current_stage=STAGE_PENDING_PR,
        bom_name="BOM-FG-01-001",
        actor="planner@epower.local",
        actor_role="计划员",
        now=now,
    )
    assert ready_upd["current_stage"] == STAGE_MATERIALS_READY
    assert ready_upd["pricing_status"] == PRICING_NOT_REQUIRED
    assert ready_upd["blocking_reason"] == ""
    assert ready_hist.to_stage == STAGE_MATERIALS_READY

    pr_upd, pr_hist = build_pr_created_tracker_update(
        current_stage=STAGE_PENDING_PR,
        material_request="MR-2026-0001",
        required_date=date(2026, 12, 25),
        shortage_count=2,
        blocking_reason="RM-STEEL：缺少有效采购单价、未指定供应商",
        actor="planner@epower.local",
        actor_role="计划员",
        now=now,
    )
    assert pr_upd["current_stage"] == STAGE_PENDING_PRICING
    assert pr_upd["material_request"] == "MR-2026-0001"
    assert pr_upd["pricing_status"] == PRICING_PENDING
    assert pr_upd["current_owner_roles"] == "开发采购"
    assert pr_hist.to_stage == STAGE_PENDING_PRICING

    partial_readiness = evaluate_pr_pricing_readiness(
        [
            PRLinePricingState(
                material_request_item="MRI-1",
                item_code="RM-STEEL",
                item_name="304不锈钢板",
                qty=10.0,
                uom="Kg",
                schedule_date=date(2026, 12, 25),
                warehouse="Stores - ETM",
                designated_supplier="SUP-A",
                confirmed_rate=18.0,
                active_item_price_rate=18.0,
            ),
            PRLinePricingState(
                material_request_item="MRI-2",
                item_code="RM-SCREW",
                item_name="M4螺丝",
                qty=20.0,
                uom="Nos",
                schedule_date=date(2026, 12, 25),
                warehouse="Stores - ETM",
                designated_supplier="",
                confirmed_rate=None,
                active_item_price_rate=None,
            ),
        ]
    )
    partial_upd, _ = build_pricing_updated_tracker_update(
        current_stage=STAGE_PENDING_PRICING,
        readiness=partial_readiness,
        updated_items_summary="RM-STEEL=18.0",
        actor="sourcing@epower.local",
        actor_role="开发采购",
        now=now,
    )
    assert partial_upd["current_stage"] == STAGE_PENDING_PRICING
    assert partial_upd["pricing_status"] == PRICING_PENDING

    full_readiness = evaluate_pr_pricing_readiness(
        [
            PRLinePricingState(
                material_request_item="MRI-1",
                item_code="RM-STEEL",
                item_name="304不锈钢板",
                qty=10.0,
                uom="Kg",
                schedule_date=date(2026, 12, 25),
                warehouse="Stores - ETM",
                designated_supplier="SUP-A",
                confirmed_rate=18.0,
                active_item_price_rate=18.0,
            ),
        ]
    )
    ready_price_upd, ready_price_hist = build_pricing_updated_tracker_update(
        current_stage=STAGE_PENDING_PRICING,
        readiness=full_readiness,
        updated_items_summary="RM-STEEL=18.0",
        actor="sourcing@epower.local",
        actor_role="开发采购",
        now=now,
    )
    assert ready_price_upd["current_stage"] == STAGE_PENDING_PO
    assert ready_price_upd["pricing_status"] == PRICING_READY
    assert ready_price_upd["current_owner_roles"] == "执行采购"
    assert ready_price_hist.to_stage == STAGE_PENDING_PO

    blk_upd, blk_hist = build_po_gate_blocked_tracker_update(
        current_stage=STAGE_PENDING_PRICING,
        blocking_reason="RM-SCREW：缺少有效采购单价",
        actor="buyer@epower.local",
        actor_role="执行采购",
        now=now,
    )
    assert "缺少有效采购单价" in blk_upd["blocking_reason"]
    assert blk_hist.event_type == "执行采购拦截"

    draft_upd, _ = build_po_drafts_created_tracker_update(
        current_stage=STAGE_PENDING_PO,
        existing_pos=["PO-001"],
        new_pos=["PO-001", "PO-002"],
        actor="buyer@epower.local",
        actor_role="执行采购",
        now=now,
    )
    assert draft_upd["current_stage"] == STAGE_PENDING_PO
    assert draft_upd["linked_purchase_orders"] == "PO-001, PO-002"

    partial_sub, _ = build_po_submitted_tracker_update(
        current_stage=STAGE_PENDING_PO,
        all_linked_pos=["PO-001", "PO-002"],
        remaining_draft_pos=["PO-002"],
        submitted_po="PO-001",
        all_pr_lines_covered=True,
        actor="buyer@epower.local",
        actor_role="执行采购",
        now=now,
    )
    assert partial_sub["current_stage"] == STAGE_PENDING_PO
    assert "PO-002" in partial_sub["blocking_reason"]

    done_sub, done_hist = build_po_submitted_tracker_update(
        current_stage=STAGE_PENDING_PO,
        all_linked_pos=["PO-001", "PO-002"],
        remaining_draft_pos=[],
        submitted_po="PO-002",
        all_pr_lines_covered=True,
        actor="buyer@epower.local",
        actor_role="执行采购",
        now=now,
    )
    assert done_sub["current_stage"] == STAGE_PO_COMPLETED
    assert done_sub["blocking_reason"] == ""
    assert done_sub["current_owner_roles"] == ""
    assert done_sub["linked_purchase_orders"] == "PO-001, PO-002"
    assert done_hist.to_stage == STAGE_PO_COMPLETED


def test_cross_order_supply_allocation_deduction_and_fifo_po_slicing() -> None:
    req_date = date(2026, 12, 25)
    bom_items = [
        BOMItemSnapshot(
            "RM-STEEL",
            "304不锈钢板",
            1.0,
            "Kg",
            conversion_factor=1.0,
            stock_qty=1.0,
            stock_uom="Kg",
        )
    ]

    # Line 1 consumes 80 out of 100 stock -> 0 shortage
    s1 = summarize_on_time_supply(
        item_code="RM-STEEL",
        bin_actual_qty=100.0,
        bin_reserved_qty=0.0,
        bin_ordered_qty=40.0,
        open_po_lines=[
            OpenPOLineInput("RM-STEEL", 15.0, date(2026, 12, 21), "PO-002", "POI-2"),
            OpenPOLineInput("RM-STEEL", 25.0, date(2026, 12, 19), "PO-001", "POI-1"),
        ],
        required_date=req_date,
        has_po_breakdown=True,
    )
    plan1 = compute_net_shortage_plan(
        so_qty=80.0,
        bom_qty=1.0,
        bom_items=bom_items,
        supplies_by_item={"RM-STEEL": s1},
        required_date=req_date,
    )
    assert plan1.is_materials_ready is True
    assert plan1.lines[0].allocated_stock_qty == 80.0
    assert plan1.lines[0].allocated_on_time_po_qty == 0.0

    # Line 2 sees 20 remaining stock + 40 on-time PO -> allocates 20 stock + 40 PO (FIFO)
    alloc_after_line1 = ExistingSupplyAllocation(allocated_stock_qty=80.0)
    s2 = summarize_on_time_supply(
        item_code="RM-STEEL",
        bin_actual_qty=100.0,
        bin_reserved_qty=0.0,
        bin_ordered_qty=40.0,
        open_po_lines=[
            OpenPOLineInput("RM-STEEL", 15.0, date(2026, 12, 21), "PO-002", "POI-2"),
            OpenPOLineInput("RM-STEEL", 25.0, date(2026, 12, 19), "PO-001", "POI-1"),
        ],
        required_date=req_date,
        existing_allocation=alloc_after_line1,
        has_po_breakdown=True,
    )
    assert s2.available_qty == 20.0
    assert s2.on_time_ordered_qty == 40.0
    plan2 = compute_net_shortage_plan(
        so_qty=80.0,
        bom_qty=1.0,
        bom_items=bom_items,
        supplies_by_item={"RM-STEEL": s2},
        required_date=req_date,
    )
    line2 = plan2.lines[0]
    assert line2.allocated_stock_qty == 20.0
    assert line2.allocated_on_time_po_qty == 40.0
    assert line2.net_shortage == 20.0
    assert line2.allocated_po_slices == (
        AllocatedPOLineSlice("PO-001", "POI-1", 25.0, date(2026, 12, 19)),
        AllocatedPOLineSlice("PO-002", "POI-2", 15.0, date(2026, 12, 21)),
    )

    # Line 3 sees 0 stock + 0 free PO when all POs are earmarked or allocated
    alloc_after_line2 = ExistingSupplyAllocation(
        allocated_stock_qty=100.0,
        allocated_po_by_item={"POI-1": 25.0, "POI-2": 15.0},
    )
    s3 = summarize_on_time_supply(
        item_code="RM-STEEL",
        bin_actual_qty=100.0,
        bin_reserved_qty=0.0,
        bin_ordered_qty=40.0,
        open_po_lines=[
            OpenPOLineInput("RM-STEEL", 15.0, date(2026, 12, 21), "PO-002", "POI-2"),
            OpenPOLineInput("RM-STEEL", 25.0, date(2026, 12, 19), "PO-001", "POI-1"),
        ],
        required_date=req_date,
        existing_allocation=alloc_after_line2,
        has_po_breakdown=True,
    )
    assert s3.available_qty == 0.0
    assert s3.on_time_ordered_qty == 0.0

    # With has_po_breakdown=True and empty open_po_lines, do NOT fall back to bin_ordered_qty
    s_earmarked_only = summarize_on_time_supply(
        item_code="RM-STEEL",
        bin_actual_qty=0.0,
        bin_reserved_qty=0.0,
        bin_ordered_qty=30.0,
        open_po_lines=[],
        required_date=req_date,
        has_po_breakdown=True,
    )
    assert s_earmarked_only.on_time_ordered_qty == 0.0

    # Releasing Line 1 restores 80 stock for Line 4
    alloc_after_release = ExistingSupplyAllocation(
        allocated_stock_qty=20.0,
        allocated_po_by_item={"POI-1": 25.0, "POI-2": 15.0},
    )
    s4 = summarize_on_time_supply(
        item_code="RM-STEEL",
        bin_actual_qty=100.0,
        bin_reserved_qty=0.0,
        bin_ordered_qty=40.0,
        open_po_lines=[
            OpenPOLineInput("RM-STEEL", 15.0, date(2026, 12, 21), "PO-002", "POI-2"),
            OpenPOLineInput("RM-STEEL", 25.0, date(2026, 12, 19), "PO-001", "POI-1"),
        ],
        required_date=req_date,
        existing_allocation=alloc_after_release,
        has_po_breakdown=True,
    )
    assert s4.available_qty == 80.0


def test_cross_uom_so_qty_conversion_and_po_mr_cancel_builders() -> None:
    assert resolve_so_stock_qty(so_qty=5.0, conversion_factor=10.0, stock_qty=None) == 50.0
    assert resolve_so_stock_qty(so_qty=5.0, conversion_factor=10.0, stock_qty=50.0) == 50.0
    with pytest.raises(ValueError, match="换算"):
        resolve_so_stock_qty(so_qty=5.0, conversion_factor=0.0, stock_qty=None)

    bom_items = [
        BOMItemSnapshot(
            "RM-STEEL",
            "304不锈钢板",
            2.0,
            "Kg",
            conversion_factor=1.0,
            stock_qty=2.0,
            stock_uom="Kg",
        )
    ]
    # SO is 5 Box (factor 10 -> 50 Nos); BOM is 2 Kg per 1 Nos -> gross_qty = 100 Kg
    plan = compute_net_shortage_plan(
        so_qty=5.0,
        so_conversion_factor=10.0,
        bom_qty=1.0,
        bom_conversion_factor=1.0,
        bom_items=bom_items,
        supplies_by_item={"RM-STEEL": InventorySupplyInput("RM-STEEL", 10.0, 0.0)},
        required_date=date(2026, 12, 25),
    )
    assert plan.lines[0].gross_qty == 100.0
    assert plan.lines[0].net_shortage == 90.0

    # BOM output UOM factor = 2 (1 Pair=2 Nos -> 2 Kg/Pair = 1 Kg/Nos -> 50 Nos * 1 = 50)
    plan_bom_uom = compute_net_shortage_plan(
        so_qty=5.0,
        so_conversion_factor=10.0,
        bom_qty=1.0,
        bom_conversion_factor=2.0,
        bom_items=bom_items,
        supplies_by_item={},
        required_date=date(2026, 12, 25),
    )
    assert plan_bom_uom.lines[0].gross_qty == 50.0

    now = datetime(2026, 12, 13, 21, 0, 0)
    po_cancel_upd, po_cancel_hist = build_po_cancelled_tracker_update(
        current_stage=STAGE_PO_COMPLETED,
        remaining_pos=["PO-001"],
        remaining_draft_pos=[],
        cancelled_po="PO-002",
        all_pr_lines_covered=False,
        actor="buyer@epower.local",
        actor_role="执行采购",
        now=now,
    )
    assert po_cancel_upd["current_stage"] == STAGE_PENDING_PO
    assert po_cancel_upd["linked_purchase_orders"] == "PO-001"
    assert po_cancel_upd["current_owner_roles"] == "执行采购"
    assert po_cancel_upd["stage_entered_at"] == now
    assert "PO-002" in po_cancel_upd["blocking_reason"]
    assert po_cancel_hist.event_type == "采购订单取消"
    assert po_cancel_hist.to_stage == STAGE_PENDING_PO

    # Cancelling PO on an already-cancelled tracker stays 已取消 while removing cancelled PO
    po_cancel_stay, _ = build_po_cancelled_tracker_update(
        current_stage=STAGE_CANCELLED,
        remaining_pos=[],
        remaining_draft_pos=[],
        cancelled_po="PO-002",
        all_pr_lines_covered=False,
        actor="buyer@epower.local",
        actor_role="执行采购",
        now=now,
    )
    assert po_cancel_stay["current_stage"] == STAGE_CANCELLED
    assert po_cancel_stay["linked_purchase_orders"] == ""

    mr_cancel_upd, mr_cancel_hist = build_mr_cancelled_tracker_update(
        current_stage=STAGE_PENDING_PRICING,
        cancelled_mr="MR-2026-0001",
        actor="planner@epower.local",
        actor_role="计划员",
        now=now,
    )
    assert mr_cancel_upd["current_stage"] == STAGE_PENDING_PR
    assert mr_cancel_upd["material_request"] == ""
    assert mr_cancel_upd["pricing_status"] == "未开始"
    assert mr_cancel_upd["current_owner_roles"] == "计划员"
    assert mr_cancel_hist.event_type == "采购请购单取消"


def test_receipts_do_not_free_reserved_supply() -> None:
    # Eight units were promised from PO1. Only three remain in transit.
    supply = summarize_on_time_supply(
        item_code="RM",
        bin_actual_qty=7,
        bin_reserved_qty=0,
        bin_ordered_qty=3,
        open_po_lines=[OpenPOLineInput("RM", 3, "2026-12-14", "PO1", "ROW1")],
        required_date=date(2026, 12, 15),
        existing_allocation=ExistingSupplyAllocation(allocated_po_by_item={"ROW1": 8}),
    )
    assert supply.available_qty == 2
    assert supply.on_time_ordered_qty == 0
    with pytest.raises(ValueError):
        compute_net_shortage_plan(
            so_qty=1,
            bom_qty=1,
            bom_conversion_factor=0,
            bom_items=[BOMItemSnapshot(item_code="RM", item_name="RM", qty=1, uom="Nos")],
            supplies_by_item={},
            required_date=date(2026, 12, 15),
        )
