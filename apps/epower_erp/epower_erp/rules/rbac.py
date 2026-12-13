from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from typing import Any

BUSINESS_ROLES: tuple[str, ...] = (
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

ADMIN_ROLES: frozenset[str] = frozenset({"System Manager", "Administrator"})
PURCHASING_ROLES: frozenset[str] = frozenset({"开发采购", "执行采购"})
PRIVILEGED_PURCHASING_ROLES: frozenset[str] = PURCHASING_ROLES | ADMIN_ROLES
AUTHORIZED_TRACKER_ROLES: frozenset[str] = frozenset(BUSINESS_ROLES) | ADMIN_ROLES

PURCHASE_ORDER_SENSITIVE_FIELDS: tuple[str, ...] = (
    "total",
    "base_total",
    "net_total",
    "base_net_total",
    "grand_total",
    "base_grand_total",
    "rounded_total",
    "base_rounded_total",
    "total_taxes_and_charges",
    "base_total_taxes_and_charges",
    "in_words",
    "base_in_words",
    "advance_paid",
)

PURCHASE_ORDER_ITEM_SENSITIVE_FIELDS: tuple[str, ...] = (
    "rate",
    "base_rate",
    "price_list_rate",
    "base_price_list_rate",
    "net_rate",
    "base_net_rate",
    "amount",
    "base_amount",
    "net_amount",
    "base_net_amount",
)

ITEM_PRICE_SENSITIVE_FIELDS: tuple[str, ...] = ("price_list_rate",)

MATERIAL_REQUEST_ITEM_SENSITIVE_FIELDS: tuple[str, ...] = (
    "rate",
    "amount",
    "epower_confirmed_rate",
    "epower_item_price",
)

SENSITIVE_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        *PURCHASE_ORDER_SENSITIVE_FIELDS,
        *PURCHASE_ORDER_ITEM_SENSITIVE_FIELDS,
        *ITEM_PRICE_SENSITIVE_FIELDS,
        *MATERIAL_REQUEST_ITEM_SENSITIVE_FIELDS,
        "purchase_rate",
        "purchase_unit_price",
        "unit_price",
        "po_amount",
        "po_total",
        "confirmed_rate",
        "historical_prices",
        "historical_price",
        "latest_historical_price",
        "last_purchase_rate",
        "reference_price",
        "estimated_amount",
        "estimated_total",
        "line_amount",
        "total_amount",
        "item_price",
    }
)


def _is_guest(user: str | None) -> bool:
    return user is not None and user in ("", "Guest")


def has_any_role(
    roles: Iterable[str],
    allowed_roles: frozenset[str],
    user: str | None = None,
) -> bool:
    """Return True if non-guest user is Administrator or holds any allowed role."""
    if _is_guest(user):
        return False
    if user == "Administrator":
        return True
    return bool(set(roles) & allowed_roles)


def can_view_purchase_pricing(roles: Iterable[str], user: str | None = None) -> bool:
    """Return True iff the user is Administrator or holds a purchasing/admin role."""
    return has_any_role(roles, PRIVILEGED_PURCHASING_ROLES, user=user)


def can_access_tracker_view(roles: Iterable[str], user: str | None = None) -> bool:
    """Return True for logged-in users with any canonical business role or admin role."""
    return has_any_role(roles, AUTHORIZED_TRACKER_ROLES, user=user)


def can_read_purchase_order(roles: Iterable[str], user: str | None = None) -> bool:
    """Only purchasing roles and admins may read Purchase Orders and their amounts."""
    return can_view_purchase_pricing(roles, user=user)


def can_read_item_price(
    roles: Iterable[str],
    *,
    is_buying: bool,
    user: str | None = None,
) -> bool:
    """Restrict buying Item Price rows to purchasing roles and admins."""
    if not can_access_tracker_view(roles, user=user):
        return False
    if is_buying:
        return can_view_purchase_pricing(roles, user=user)
    return True


def _redact_mapping(mapping: Mapping[str, Any]) -> dict[str, Any]:
    return {
        str(k): _redact_value(v)
        for k, v in mapping.items()
        if k not in SENSITIVE_PAYLOAD_KEYS
    }


def _redact_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return _redact_mapping(value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return deepcopy(value)


def strip_sensitive_purchasing_fields(
    payload: Mapping[str, Any],
    roles: Iterable[str],
    user: str | None = None,
) -> dict[str, Any]:
    """Return a copy of payload with purchase prices and PO amounts stripped unless authorized."""
    if can_view_purchase_pricing(roles, user=user):
        return deepcopy(dict(payload))
    return _redact_mapping(payload)
