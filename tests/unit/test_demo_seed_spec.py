from __future__ import annotations

from epower_erp.rules.demo_seed_spec import (
    DEMO_CUSTOMERS,
    DEMO_FG_ITEMS,
    DEMO_RM_ITEMS,
    DEMO_SO_SCENARIOS,
    DEMO_SUPPLIERS,
    DEMO_USERS,
    resolve_demo_password,
    validate_demo_seed_spec,
)
from epower_erp.rules.rbac import BUSINESS_ROLES


def test_demo_seed_spec_covers_nine_rbac_roles_and_five_scenarios() -> None:
    validate_demo_seed_spec()

    assert len(DEMO_USERS) == 9
    assert {u.role for u in DEMO_USERS} == set(BUSINESS_ROLES)
    assert len({u.email for u in DEMO_USERS}) == 9

    assert len(DEMO_CUSTOMERS) >= 3
    assert len(DEMO_SUPPLIERS) >= 3
    assert len(DEMO_FG_ITEMS) == 5
    assert len(DEMO_RM_ITEMS) >= 6

    assert len(DEMO_SO_SCENARIOS) == 5
    seed_keys = [s.seed_key for s in DEMO_SO_SCENARIOS]
    assert len(set(seed_keys)) == 5

    urgent = next(s for s in DEMO_SO_SCENARIOS if s.target_state == "urgent_tomorrow_escalated")
    assert urgent.delivery_offset_days == 1
    assert urgent.backdate_minutes > 240

    rejected = next(s for s in DEMO_SO_SCENARIOS if s.target_state == "bom_rejected")
    assert rejected.reject_reason
    assert len(rejected.bom_items) > len(rejected.rejected_bom_items)

    assert resolve_demo_password("CustomPass!1") == "CustomPass!1"
    assert resolve_demo_password("")
