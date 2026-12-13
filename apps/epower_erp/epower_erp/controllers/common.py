from __future__ import annotations

from dataclasses import asdict
from typing import Any

import frappe

from epower_erp.rules.rbac import BUSINESS_ROLES
from epower_erp.rules.so_tracking import HistoryEntrySpec


def resolve_actor_role(user: str, preferred_role: str | None = None) -> str:
    """Resolve the actor's primary canonical business role (or admin role)."""
    roles = frappe.get_roles(user)
    if preferred_role and preferred_role in roles:
        return preferred_role
    for role in BUSINESS_ROLES:
        if role in roles:
            return role
    if "System Manager" in roles:
        return "System Manager"
    return "Administrator"


def apply_tracker_transition(
    tracker: Any,
    updates: dict[str, Any],
    history: HistoryEntrySpec,
) -> None:
    """Apply state updates and append a history row to an SO Line Tracker document."""
    for fieldname, value in updates.items():
        tracker.set(fieldname, value)
    tracker.append("history", asdict(history))
