from __future__ import annotations

from datetime import datetime

import pytest
from epower_erp.rules.bom_review import (
    BOM_APPROVED,
    BOM_PENDING_REVIEW,
    BOM_REJECTED,
    BOMItemSnapshot,
    build_bom_approved_tracker_update,
    build_bom_rejected_tracker_update,
    build_bom_submitted_tracker_update,
    can_draft_bom,
    can_review_bom,
    compute_bom_version_diff,
    validate_bom_approval_prerequisites,
    validate_bom_approver,
    validate_bom_not_rejected,
    validate_bom_submit_for_review,
)
from epower_erp.rules.rd_workflow import RELEASE_APPROVED, RELEASE_PENDING
from epower_erp.rules.so_tracking import (
    CONFIRM_APPROVED,
    CONFIRM_PENDING,
    STAGE_CANCELLED,
    STAGE_PARALLEL_RD,
    STAGE_PENDING_BOM,
    STAGE_PENDING_PR,
)


def test_bom_role_and_no_self_approval_guards() -> None:
    assert can_draft_bom(["结构工程师"], user="struct@epower.local") is True
    assert can_draft_bom(["研发主管"], user="lead@epower.local") is False
    assert can_review_bom(["研发主管"], user="lead@epower.local") is True
    assert can_review_bom(["结构工程师"], user="struct@epower.local") is False

    # Normal lead approving another engineer's BOM passes
    validate_bom_approver(
        actor="lead@epower.local",
        actor_roles=["研发主管"],
        bom_owner="struct@epower.local",
    )

    # Engineer with dual role cannot self-approve their own BOM
    with pytest.raises(PermissionError, match="不可审核通过自己创建"):
        validate_bom_approver(
            actor="dual@epower.local",
            actor_roles=["结构工程师", "研发主管"],
            bom_owner="dual@epower.local",
        )

    with pytest.raises(PermissionError, match="研发主管"):
        validate_bom_approver(
            actor="struct@epower.local",
            actor_roles=["结构工程师"],
            bom_owner="other@epower.local",
        )


def test_bom_approval_triple_precondition_hard_gate() -> None:
    with pytest.raises(ValueError, match="符方未通过.*样板确认未通过.*物料放行未完成"):
        validate_bom_approval_prerequisites(
            spec_status=CONFIRM_PENDING,
            sample_status=CONFIRM_PENDING,
            material_release_status=RELEASE_PENDING,
            current_stage=STAGE_PENDING_BOM,
        )

    with pytest.raises(ValueError, match="物料放行未完成"):
        validate_bom_approval_prerequisites(
            spec_status=CONFIRM_APPROVED,
            sample_status=CONFIRM_APPROVED,
            material_release_status=RELEASE_PENDING,
            current_stage=STAGE_PENDING_BOM,
        )

    with pytest.raises(ValueError, match="已取消"):
        validate_bom_approval_prerequisites(
            spec_status=CONFIRM_APPROVED,
            sample_status=CONFIRM_APPROVED,
            material_release_status=RELEASE_APPROVED,
            current_stage=STAGE_CANCELLED,
        )

    # All three met -> passes without raising
    validate_bom_approval_prerequisites(
        spec_status=CONFIRM_APPROVED,
        sample_status=CONFIRM_APPROVED,
        material_release_status=RELEASE_APPROVED,
        current_stage=STAGE_PENDING_BOM,
    )


def test_bom_revision_validation_and_version_diff_computation() -> None:
    v1 = [
        BOMItemSnapshot("RM-STEEL-01", "304不锈钢板", 2.0, "Kg"),
        BOMItemSnapshot("RM-SCREW-02", "M4螺丝", 4.0, "Nos"),
        BOMItemSnapshot("RM-OLD-03", "旧款垫片", 1.0, "Nos"),
    ]
    v2 = [
        BOMItemSnapshot("RM-STEEL-01", "304不锈钢板", 2.5, "Kg"),
        BOMItemSnapshot("RM-SCREW-02", "M4螺丝", 4.0, "Nos"),
        BOMItemSnapshot("RM-NEW-04", "防松螺母", 4.0, "Nos"),
    ]

    with pytest.raises(ValueError, match="改动说明"):
        validate_bom_submit_for_review(revision_no=2, revision_note="  ", items=v2)

    validate_bom_submit_for_review(revision_no=1, revision_note="", items=v1)
    validate_bom_submit_for_review(revision_no=2, revision_note="增加防松螺母并加厚钢板", items=v2)

    diff = compute_bom_version_diff(v1, v2)
    assert [item.item_code for item in diff.added] == ["RM-NEW-04"]
    assert [item.item_code for item in diff.removed] == ["RM-OLD-03"]
    assert len(diff.changed) == 1
    assert diff.changed[0].item_code == "RM-STEEL-01"
    assert diff.changed[0].old_qty == 2.0
    assert diff.changed[0].new_qty == 2.5
    assert diff.changed[0].delta == 0.5
    assert diff.unchanged_count == 1
    assert "新增 1 项" in diff.summary
    assert "删除 1 项" in diff.summary
    assert "单耗变更 1 项" in diff.summary


def test_bom_approve_and_reject_tracker_transitions() -> None:
    now = datetime(2026, 12, 13, 18, 0, 0)

    rej_updates, rej_hist = build_bom_rejected_tracker_update(
        current_stage=STAGE_PENDING_BOM,
        rejected_bom="BOM-FG-01-001",
        next_draft_bom="BOM-FG-01-002",
        reject_reason="缺少防松螺母且钢板单耗偏低",
        actor="lead@epower.local",
        actor_role="研发主管",
        now=now,
    )
    assert rej_updates["current_stage"] == STAGE_PENDING_BOM
    assert rej_updates["bom_review_status"] == BOM_REJECTED
    assert rej_updates["active_bom"] == "BOM-FG-01-002"
    assert rej_updates["current_owner_roles"] == "结构工程师"
    assert "缺少防松螺母" in rej_updates["blocking_reason"]
    assert rej_hist.event_type == "BOM审核驳回"

    app_updates, app_hist = build_bom_approved_tracker_update(
        current_stage=STAGE_PENDING_BOM,
        bom_name="BOM-FG-01-002",
        actor="lead@epower.local",
        actor_role="研发主管",
        now=now,
    )
    assert app_updates["current_stage"] == STAGE_PENDING_PR
    assert app_updates["bom_review_status"] == BOM_APPROVED
    assert app_updates["active_bom"] == "BOM-FG-01-002"
    assert app_updates["current_owner_roles"] == "计划员"
    assert app_hist.to_stage == STAGE_PENDING_PR

    # Rejecting or submitting an early BOM before release must not jump past R&D confirmation
    early_sub, _ = build_bom_submitted_tracker_update(
        current_stage=STAGE_PARALLEL_RD,
        bom_name="BOM-FG-01-001",
        revision_no=1,
        diff_summary="初版提交",
        actor="struct@epower.local",
        actor_role="结构工程师",
        now=now,
    )
    assert early_sub["bom_review_status"] == BOM_PENDING_REVIEW
    assert "current_owner_roles" not in early_sub

    early_rej, _ = build_bom_rejected_tracker_update(
        current_stage=STAGE_PARALLEL_RD,
        rejected_bom="BOM-FG-01-001",
        next_draft_bom="BOM-FG-01-002",
        reject_reason="提前评审驳回",
        actor="lead@epower.local",
        actor_role="研发主管",
        now=now,
    )
    assert early_rej["current_stage"] == STAGE_PARALLEL_RD
    assert "current_owner_roles" not in early_rej

    with pytest.raises(ValueError, match="已驳回"):
        validate_bom_not_rejected(BOM_REJECTED)
