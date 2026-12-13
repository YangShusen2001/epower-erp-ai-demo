from __future__ import annotations

from datetime import date, datetime

import pytest
from epower_erp.rules.so_tracking import (
    BOM_NOT_STARTED,
    CONFIRM_PENDING,
    INITIAL_BLOCKING_REASON,
    INITIAL_OWNER_ROLES,
    PRICING_NOT_STARTED,
    RELEASE_NOT_STARTED,
    STAGE_CANCELLED,
    STAGE_PARALLEL_RD,
    SalesOrderLineInput,
    build_cancel_transition,
    build_initial_tracker_specs,
    build_tracker_view_payload,
)


def test_build_initial_tracker_specs_creates_one_to_one_trackers_per_line() -> None:
    now = datetime(2026, 12, 13, 10, 30, 0)
    specs = build_initial_tracker_specs(
        sales_order="SO-2026-0001",
        customer="华东五金客户A",
        order_delivery_date=date(2026, 12, 25),
        items=[
            SalesOrderLineInput(
                sales_order_item="SOI-001",
                idx=1,
                item_code="FG-LOCK-01",
                item_name="精密门锁外壳",
                qty=100.0,
                uom="箱",
                conversion_factor=10.0,
                stock_qty=1000.0,
                stock_uom="件",
                delivery_date=date(2026, 12, 20),
            ),
            SalesOrderLineInput(
                sales_order_item="SOI-002",
                idx=2,
                item_code="FG-HINGE-02",
                item_name="不锈钢合页",
                qty=250.0,
                uom="件",
                delivery_date=None,
            ),
        ],
        actor="sales1@epower.local",
        actor_role="销售跟单",
        now=now,
    )

    assert len(specs) == 2

    first, second = specs
    assert first.sales_order == "SO-2026-0001"
    assert first.sales_order_item == "SOI-001"
    assert first.so_item_idx == 1
    assert first.customer == "华东五金客户A"
    assert first.item_code == "FG-LOCK-01"
    assert first.qty == 100.0
    assert first.uom == "箱"
    assert first.stock_qty == 1000.0
    assert first.stock_uom == "件"
    assert first.conversion_factor == 10.0
    assert first.delivery_date == date(2026, 12, 20)
    assert first.current_stage == STAGE_PARALLEL_RD
    assert first.spec_confirm_status == CONFIRM_PENDING
    assert first.sample_confirm_status == CONFIRM_PENDING
    assert first.material_release_status == RELEASE_NOT_STARTED
    assert first.bom_review_status == BOM_NOT_STARTED
    assert first.pricing_status == PRICING_NOT_STARTED
    assert first.blocking_reason == INITIAL_BLOCKING_REASON
    assert first.current_owner_roles == INITIAL_OWNER_ROLES
    assert first.stage_entered_at == now
    assert first.initial_history.event_type == "销售订单提交"
    assert first.initial_history.from_stage == ""
    assert first.initial_history.to_stage == STAGE_PARALLEL_RD
    assert first.initial_history.actor == "sales1@epower.local"
    assert first.initial_history.actor_role == "销售跟单"

    # Line without delivery_date falls back to SO header delivery_date
    assert second.sales_order_item == "SOI-002"
    assert second.so_item_idx == 2
    assert second.stock_qty == 250.0
    assert second.stock_uom == "件"
    assert second.conversion_factor == 1.0
    assert second.delivery_date == date(2026, 12, 25)
    assert second.current_stage == STAGE_PARALLEL_RD


def test_build_initial_tracker_specs_rejects_invalid_inputs() -> None:
    now = datetime(2026, 12, 13, 10, 30, 0)
    valid_line = SalesOrderLineInput(
        sales_order_item="SOI-001",
        idx=1,
        item_code="FG-LOCK-01",
        item_name="精密门锁外壳",
        qty=10.0,
        uom="件",
        delivery_date="2026-12-20",
    )

    with pytest.raises(ValueError, match="明细行"):
        build_initial_tracker_specs(
            sales_order="SO-1",
            customer="客户A",
            order_delivery_date="2026-12-25",
            items=[],
            actor="sales1@epower.local",
            actor_role="销售跟单",
            now=now,
        )

    with pytest.raises(ValueError, match="数量"):
        build_initial_tracker_specs(
            sales_order="SO-1",
            customer="客户A",
            order_delivery_date="2026-12-25",
            items=[
                SalesOrderLineInput(
                    sales_order_item="SOI-001",
                    idx=1,
                    item_code="FG-1",
                    item_name="成品1",
                    qty=0,
                    uom="件",
                    delivery_date="2026-12-20",
                )
            ],
            actor="sales1@epower.local",
            actor_role="销售跟单",
            now=now,
        )

    with pytest.raises(ValueError, match="重复"):
        build_initial_tracker_specs(
            sales_order="SO-1",
            customer="客户A",
            order_delivery_date="2026-12-25",
            items=[valid_line, valid_line],
            actor="sales1@epower.local",
            actor_role="销售跟单",
            now=now,
        )

    with pytest.raises(ValueError, match="交期"):
        build_initial_tracker_specs(
            sales_order="SO-1",
            customer="客户A",
            order_delivery_date=None,
            items=[
                SalesOrderLineInput(
                    sales_order_item="SOI-001",
                    idx=1,
                    item_code="FG-1",
                    item_name="成品1",
                    qty=5,
                    uom="件",
                    delivery_date=None,
                )
            ],
            actor="sales1@epower.local",
            actor_role="销售跟单",
            now=now,
        )


def test_build_cancel_transition_sets_cancelled_stage_and_history() -> None:
    now = datetime(2026, 12, 13, 14, 0, 0)
    updates, history = build_cancel_transition(
        current_stage=STAGE_PARALLEL_RD,
        actor="sales1@epower.local",
        actor_role="销售跟单",
        now=now,
    )

    assert updates["current_stage"] == STAGE_CANCELLED
    assert updates["blocking_reason"] == "销售订单已取消"
    assert updates["current_owner_roles"] == ""
    assert updates["stage_entered_at"] == now
    assert history.event_type == "销售订单取消"
    assert history.from_stage == STAGE_PARALLEL_RD
    assert history.to_stage == STAGE_CANCELLED
    assert history.actor == "sales1@epower.local"


def test_build_tracker_view_payload_structures_fields_and_redacts_prices() -> None:
    tracker = {
        "name": "SOLT-SO-2026-0001-1",
        "sales_order": "SO-2026-0001",
        "sales_order_item": "SOI-001",
        "so_item_idx": 1,
        "customer": "华东五金客户A",
        "item_code": "FG-LOCK-01",
        "item_name": "精密门锁外壳",
        "qty": 100.0,
        "uom": "件",
        "delivery_date": "2026-12-20",
        "current_stage": STAGE_PARALLEL_RD,
        "blocking_reason": INITIAL_BLOCKING_REASON,
        "current_owner_roles": INITIAL_OWNER_ROLES,
        "stage_entered_at": "2026-12-13 10:30:00",
        "spec_confirm_status": CONFIRM_PENDING,
        "spec_confirmed_by": "",
        "spec_confirmed_at": None,
        "spec_confirm_remark": "",
        "sample_confirm_status": CONFIRM_PENDING,
        "sample_confirmed_by": "",
        "sample_confirmed_at": None,
        "sample_confirm_remark": "",
        "material_release_status": RELEASE_NOT_STARTED,
        "material_released_by": "",
        "material_released_at": None,
        "material_release_reject_reason": "",
        "active_bom": "BOM-FG-LOCK-01-001",
        "bom_review_status": BOM_NOT_STARTED,
        "material_request": "MR-2026-0001",
        "pricing_status": PRICING_NOT_STARTED,
        "linked_purchase_orders": "PO-2026-0001, PO-2026-0002",
        "purchase_rate": 99.5,
        "grand_total": 9950.0,
    }
    history_rows = [
        {
            "event_time": "2026-12-13 10:30:00",
            "event_type": "销售订单提交",
            "from_stage": "",
            "to_stage": STAGE_PARALLEL_RD,
            "actor": "sales1@epower.local",
            "actor_role": "销售跟单",
            "note": "销售订单提交，自动创建销售订单行追踪记录",
        }
    ]

    sales_view = build_tracker_view_payload(
        tracker=tracker,
        history_rows=history_rows,
        roles=["销售跟单"],
        user="sales1@epower.local",
    )
    assert sales_view["current_stage"] == STAGE_PARALLEL_RD
    assert sales_view["blocking_reason"] == INITIAL_BLOCKING_REASON
    assert sales_view["parallel_confirmations"]["spec"]["status"] == CONFIRM_PENDING
    assert sales_view["parallel_confirmations"]["sample"]["status"] == CONFIRM_PENDING
    assert sales_view["linked_documents"]["sales_order"] == "SO-2026-0001"
    assert sales_view["linked_documents"]["bom"] == "BOM-FG-LOCK-01-001"
    assert sales_view["linked_documents"]["material_request"] == "MR-2026-0001"
    assert sales_view["linked_documents"]["purchase_orders"] == ["PO-2026-0001", "PO-2026-0002"]
    assert len(sales_view["history"]) == 1
    assert "purchase_rate" not in sales_view
    assert "grand_total" not in sales_view


def test_invalid_box_conversion_never_defaults_to_one() -> None:
    with pytest.raises(ValueError, match="换算"):
        build_initial_tracker_specs(
            sales_order="SO",
            customer="C",
            order_delivery_date=date(2026, 12, 15),
            items=[SalesOrderLineInput("L", 1, "FG", "FG", 5, "Box", None, 0, None, "Nos")],
            actor="sales",
            actor_role="销售跟单",
            now=datetime(2026, 12, 13),
        )
