from __future__ import annotations

from typing import Any

from epower_erp.rules.rbac import (
    ADMIN_ROLES,
    BUSINESS_ROLES,
    ITEM_PRICE_SENSITIVE_FIELDS,
    MATERIAL_REQUEST_ITEM_SENSITIVE_FIELDS,
    PRIVILEGED_PURCHASING_ROLES,
    PURCHASE_ORDER_ITEM_SENSITIVE_FIELDS,
    PURCHASE_ORDER_SENSITIVE_FIELDS,
    PURCHASING_ROLES,
    can_access_tracker_view,
    can_read_item_price,
    can_read_purchase_order,
    can_view_purchase_pricing,
    strip_sensitive_purchasing_fields,
)


def test_business_roles_match_nine_canonical_roles() -> None:
    expected = (
        "销售跟单",
        "研发工程",
        "研发项目",
        "工程文员",
        "结构工程师",
        "研发主管",
        "计划员",
        "开发采购",
        "执行采购",
    )
    assert BUSINESS_ROLES == expected
    assert len(BUSINESS_ROLES) == 9
    assert PURCHASING_ROLES == frozenset({"开发采购", "执行采购"})
    assert ADMIN_ROLES == frozenset({"System Manager", "Administrator"})
    assert PRIVILEGED_PURCHASING_ROLES == PURCHASING_ROLES | ADMIN_ROLES


def test_only_purchasing_and_admin_roles_can_view_purchase_pricing() -> None:
    for role in ("开发采购", "执行采购", "System Manager", "Administrator"):
        assert can_view_purchase_pricing([role]) is True

    assert can_view_purchase_pricing([], user="Administrator") is True

    non_purchasing = (
        "销售跟单",
        "研发工程",
        "研发项目",
        "工程文员",
        "结构工程师",
        "研发主管",
        "计划员",
    )
    for role in non_purchasing:
        assert can_view_purchase_pricing([role], user="user@epower.local") is False

    assert can_view_purchase_pricing([], user="Guest") is False


def test_purchase_order_and_buying_item_price_access_rules() -> None:
    assert "grand_total" in PURCHASE_ORDER_SENSITIVE_FIELDS
    assert "rate" in PURCHASE_ORDER_ITEM_SENSITIVE_FIELDS
    assert "price_list_rate" in ITEM_PRICE_SENSITIVE_FIELDS

    for role in ("开发采购", "执行采购", "System Manager"):
        assert can_read_purchase_order([role], user="buyer@epower.local") is True
        assert can_read_item_price([role], is_buying=True, user="buyer@epower.local") is True

    non_purchasing = (
        "销售跟单",
        "研发工程",
        "研发项目",
        "工程文员",
        "结构工程师",
        "研发主管",
        "计划员",
    )
    for role in non_purchasing:
        assert can_read_purchase_order([role], user="staff@epower.local") is False
        assert can_read_item_price([role], is_buying=True, user="staff@epower.local") is False
        assert can_read_item_price([role], is_buying=False, user="staff@epower.local") is True

    assert can_read_item_price([], is_buying=False, user="Guest") is False


def test_tracker_view_access_allows_all_business_roles_and_blocks_guest() -> None:
    for role in BUSINESS_ROLES:
        assert can_access_tracker_view([role], user="user@epower.local") is True

    assert can_access_tracker_view(["System Manager"], user="mgr@epower.local") is True
    assert can_access_tracker_view([], user="Administrator") is True
    assert can_access_tracker_view([], user="Guest") is False
    assert can_access_tracker_view(["销售跟单"], user="Guest") is False
    assert can_access_tracker_view([], user="") is False
    assert can_access_tracker_view(["Unrelated Role"], user="other@epower.local") is False


def test_strip_sensitive_purchasing_fields_protects_non_purchasing_roles() -> None:
    assert "epower_confirmed_rate" in MATERIAL_REQUEST_ITEM_SENSITIVE_FIELDS
    assert "epower_item_price" in MATERIAL_REQUEST_ITEM_SENSITIVE_FIELDS
    assert "rate" in MATERIAL_REQUEST_ITEM_SENSITIVE_FIELDS
    assert "amount" in MATERIAL_REQUEST_ITEM_SENSITIVE_FIELDS

    sample: dict[str, Any] = {
        "sales_order": "SO-2026-0001",
        "current_stage": "并行研发确认",
        "purchase_rate": 42.5,
        "grand_total": 4250.0,
        "estimated_total": 4250.0,
        "linked_documents": {
            "purchase_orders": ["PO-2026-0001"],
            "po_total": 4250.0,
        },
        "items": [
            {
                "item_code": "FG-001",
                "rate": 42.5,
                "base_amount": 4250.0,
                "confirmed_rate": 42.5,
                "epower_confirmed_rate": 42.5,
                "item_price": "IP-0001",
                "epower_item_price": "IP-0001",
                "historical_prices": [{"rate": 39.0, "supplier": "供应商A"}],
                "latest_historical_price": 39.0,
                "last_purchase_rate": 39.0,
                "reference_price": 39.0,
                "estimated_amount": 425.0,
                "line_amount": 425.0,
                "total_amount": 425.0,
                "historical_price": 39.0,
            },
        ],
    }

    non_purchasing = (
        "销售跟单",
        "研发工程",
        "研发项目",
        "工程文员",
        "结构工程师",
        "研发主管",
        "计划员",
    )
    for role in non_purchasing:
        redacted = strip_sensitive_purchasing_fields(sample, [role], user="staff@epower.local")
        assert redacted["sales_order"] == "SO-2026-0001"
        assert redacted["current_stage"] == "并行研发确认"
        assert "purchase_rate" not in redacted
        assert "grand_total" not in redacted
        assert "estimated_total" not in redacted
        assert redacted["linked_documents"] == {"purchase_orders": ["PO-2026-0001"]}
        assert redacted["items"] == [{"item_code": "FG-001"}]

    # Original input must not be mutated
    assert sample["purchase_rate"] == 42.5
    assert sample["items"][0]["rate"] == 42.5

    # Purchasing and Admin roles preserve all fields
    for role in ("开发采购", "执行采购", "System Manager"):
        preserved = strip_sensitive_purchasing_fields(sample, [role], user="buyer@epower.local")
        assert preserved == sample
        assert preserved is not sample
    preserved_admin = strip_sensitive_purchasing_fields(sample, [], user="Administrator")
    assert preserved_admin == sample
