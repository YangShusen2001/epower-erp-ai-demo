from __future__ import annotations

from typing import Any

import frappe

from epower_erp.rules.rbac import can_read_purchase_order, can_view_purchase_pricing


def _user_roles(user: str | None) -> tuple[str, list[str]]:
    target_user = user or frappe.session.user
    return target_user, frappe.get_roles(target_user)


def has_purchase_order_permission(
    doc: Any,
    ptype: str = "read",
    user: str | None = None,
) -> bool | None:
    """Deny Purchase Order access for non-purchasing, non-admin users; defer otherwise."""
    target_user, roles = _user_roles(user)
    if not can_read_purchase_order(roles, user=target_user):
        return False
    return None


def get_purchase_order_permission_query_conditions(user: str | None = None) -> str:
    """Hide all Purchase Order rows in list queries for non-purchasing, non-admin users."""
    target_user, roles = _user_roles(user)
    if can_read_purchase_order(roles, user=target_user):
        return ""
    return "1=0"


def has_item_price_permission(
    doc: Any,
    ptype: str = "read",
    user: str | None = None,
) -> bool | None:
    """Deny buying Item Price access for non-purchasing, non-admin users; defer otherwise."""
    target_user, roles = _user_roles(user)
    is_buying = bool(doc.get("buying")) if doc else False
    if is_buying and not can_view_purchase_pricing(roles, user=target_user):
        return False
    return None


def get_item_price_permission_query_conditions(user: str | None = None) -> str:
    """Filter out buying Item Price rows for non-purchasing, non-admin users."""
    target_user, roles = _user_roles(user)
    if can_view_purchase_pricing(roles, user=target_user):
        return ""
    return "`tabItem Price`.buying = 0"
