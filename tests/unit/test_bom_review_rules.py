from __future__ import annotations

from datetime import datetime

import pytest
from epower_erp.rules.bom_review import (
    BOM_APPROVED,
    BOM_DRAFT,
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
    validate_bom_approve_allowed,
    validate_bom_approver,
    validate_bom_draft_allowed,
    validate_bom_not_rejected,
    validate_bom_reject_allowed,
    validate_bom_submit_allowed,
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
    STAGE_PENDING_RELEASE,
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


def test_bom_per_unit_diff_accounts_for_bom_qty_and_uom_conversion() -> None:
    v1 = [
        BOMItemSnapshot("RM-STEEL-01", "304不锈钢板", 2.0, "Kg"),
        BOMItemSnapshot("RM-SCREW-02", "M4螺丝", 4.0, "Nos"),
    ]
    # V2 uses BOM batch size 10 and "盒" (1 盒 = 10 Nos):
    # - RM-SCREW-02: 4 盒 * 10 / 10 = 4.0 Nos per unit (unchanged vs V1!)
    # - RM-STEEL-01: 25 Kg / 10 = 2.5 Kg per unit (changed +0.5 Kg per unit)
    v2 = [
        BOMItemSnapshot(
            "RM-STEEL-01", "304不锈钢板", 25.0, "Kg",
            conversion_factor=1.0, stock_qty=25.0, stock_uom="Kg",
        ),
        BOMItemSnapshot(
            "RM-SCREW-02", "M4螺丝", 4.0, "盒",
            conversion_factor=10.0, stock_qty=40.0, stock_uom="Nos",
        ),
    ]

    diff_1_2 = compute_bom_version_diff(v1, v2, previous_bom_qty=1.0, current_bom_qty=10.0)
    assert diff_1_2.unchanged_count == 1
    assert len(diff_1_2.changed) == 1
    assert diff_1_2.changed[0].item_code == "RM-STEEL-01"
    assert diff_1_2.changed[0].old_qty == 2.0
    assert diff_1_2.changed[0].new_qty == 2.5
    assert diff_1_2.changed[0].delta == 0.5
    assert diff_1_2.changed[0].uom == "Kg"

    # V3 changes RM-SCREW-02 from 4 盒 (4.0 Nos/unit) to 5 盒 (5.0 Nos/unit) on batch size 10
    v3 = [
        BOMItemSnapshot(
            "RM-STEEL-01", "304不锈钢板", 25.0, "Kg",
            conversion_factor=1.0, stock_qty=25.0, stock_uom="Kg",
        ),
        BOMItemSnapshot(
            "RM-SCREW-02", "M4螺丝", 5.0, "盒",
            conversion_factor=10.0, stock_qty=50.0, stock_uom="Nos",
        ),
    ]
    diff_2_3 = compute_bom_version_diff(v2, v3, previous_bom_qty=10.0, current_bom_qty=10.0)
    assert diff_2_3.unchanged_count == 1
    assert len(diff_2_3.changed) == 1
    assert diff_2_3.changed[0].item_code == "RM-SCREW-02"
    assert diff_2_3.changed[0].old_qty == 4.0
    assert diff_2_3.changed[0].new_qty == 5.0
    assert diff_2_3.changed[0].delta == 1.0
    assert diff_2_3.changed[0].uom == "Nos"

    with pytest.raises(ValueError, match="产出数量"):
        compute_bom_version_diff(v1, v2, previous_bom_qty=0.0, current_bom_qty=10.0)


def test_bom_stage_version_status_guards_and_v1_v2_v3_chain() -> None:
    now = datetime(2026, 12, 13, 18, 10, 0)

    # Drafting allowed in editable stages when no active BOM exists
    for stage in (STAGE_PARALLEL_RD, STAGE_PENDING_RELEASE, STAGE_PENDING_BOM):
        validate_bom_draft_allowed(
            current_stage=stage,
            active_bom="",
            bom_review_status="未开始",
        )

    # Cancelled or post-BOM stages reject draft/submit/approve/reject
    for bad_stage in (STAGE_CANCELLED, STAGE_PENDING_PR):
        with pytest.raises(ValueError):
            validate_bom_draft_allowed(
                current_stage=bad_stage,
                active_bom="",
                bom_review_status="未开始",
            )
        with pytest.raises(ValueError):
            validate_bom_submit_allowed(
                current_stage=bad_stage,
                active_bom="BOM-001",
                tracker_review_status=BOM_DRAFT,
                target_bom="BOM-001",
                bom_review_status=BOM_DRAFT,
            )
        with pytest.raises(ValueError):
            validate_bom_approve_allowed(
                current_stage=bad_stage,
                active_bom="BOM-001",
                tracker_review_status=BOM_PENDING_REVIEW,
                target_bom="BOM-001",
                bom_review_status=BOM_PENDING_REVIEW,
            )
        with pytest.raises(ValueError):
            validate_bom_reject_allowed(
                current_stage=bad_stage,
                active_bom="BOM-001",
                tracker_review_status=BOM_PENDING_REVIEW,
                target_bom="BOM-001",
                bom_review_status=BOM_PENDING_REVIEW,
                reject_reason="尝试越界驳回",
            )

    # Cannot create second draft alongside an existing draft or pending-review active BOM
    with pytest.raises(ValueError, match="有效版本"):
        validate_bom_draft_allowed(
            current_stage=STAGE_PENDING_BOM,
            active_bom="BOM-001",
            bom_review_status=BOM_DRAFT,
            target_bom="",
        )
    with pytest.raises(ValueError, match="审核中"):
        validate_bom_draft_allowed(
            current_stage=STAGE_PENDING_BOM,
            active_bom="BOM-001",
            bom_review_status=BOM_PENDING_REVIEW,
            target_bom="BOM-001",
        )
    # Rejection clone is explicitly allowed to insert next revision while V1 transitions
    validate_bom_draft_allowed(
        current_stage=STAGE_PENDING_BOM,
        active_bom="BOM-001",
        bom_review_status=BOM_PENDING_REVIEW,
        target_bom="",
        is_rejection_clone=True,
    )

    # Simulate V1 -> V2 -> V3 consecutive rejections then approval
    stage = STAGE_PENDING_BOM
    active = "BOM-001"
    status = BOM_DRAFT

    validate_bom_submit_allowed(
        current_stage=stage,
        active_bom=active,
        tracker_review_status=status,
        target_bom="BOM-001",
        bom_review_status=BOM_DRAFT,
    )
    upd, _ = build_bom_submitted_tracker_update(
        current_stage=stage,
        bom_name="BOM-001",
        revision_no=1,
        diff_summary="初版",
        actor="struct@epower.local",
        actor_role="结构工程师",
        now=now,
    )
    status = upd["bom_review_status"]

    # Reject V1 -> creates V2
    validate_bom_reject_allowed(
        current_stage=stage,
        active_bom=active,
        tracker_review_status=status,
        target_bom="BOM-001",
        bom_review_status=BOM_PENDING_REVIEW,
        reject_reason="V1 缺少防松螺母",
    )
    upd, _ = build_bom_rejected_tracker_update(
        current_stage=stage,
        rejected_bom="BOM-001",
        next_draft_bom="BOM-002",
        reject_reason="V1 缺少防松螺母",
        actor="lead@epower.local",
        actor_role="研发主管",
        now=now,
    )
    active = upd["active_bom"]
    status = upd["bom_review_status"]

    # Editing V2 draft after V1 rejection must be allowed while tracker status is BOM_REJECTED
    validate_bom_draft_allowed(
        current_stage=stage,
        active_bom=active,
        bom_review_status=status,
        target_bom="BOM-002",
        target_bom_status=BOM_DRAFT,
    )

    # Historical V1 cannot be submitted/approved/rejected
    with pytest.raises(ValueError):
        validate_bom_approve_allowed(
            current_stage=stage,
            active_bom=active,
            tracker_review_status=status,
            target_bom="BOM-001",
            bom_review_status=BOM_REJECTED,
        )

    # Submit V2 -> Reject V2 -> creates V3
    validate_bom_submit_allowed(
        current_stage=stage,
        active_bom=active,
        tracker_review_status=status,
        target_bom="BOM-002",
        bom_review_status=BOM_DRAFT,
    )
    upd, _ = build_bom_submitted_tracker_update(
        current_stage=stage,
        bom_name="BOM-002",
        revision_no=2,
        diff_summary="新增防松螺母",
        actor="struct@epower.local",
        actor_role="结构工程师",
        now=now,
    )
    status = upd["bom_review_status"]

    validate_bom_reject_allowed(
        current_stage=stage,
        active_bom=active,
        tracker_review_status=status,
        target_bom="BOM-002",
        bom_review_status=BOM_PENDING_REVIEW,
        reject_reason="V2 螺丝单耗偏低",
    )
    upd, _ = build_bom_rejected_tracker_update(
        current_stage=stage,
        rejected_bom="BOM-002",
        next_draft_bom="BOM-003",
        reject_reason="V2 螺丝单耗偏低",
        actor="lead@epower.local",
        actor_role="研发主管",
        now=now,
    )
    active = upd["active_bom"]
    status = upd["bom_review_status"]

    # Submit V3 -> Approve V3 -> locks tracker at STAGE_PENDING_PR
    validate_bom_submit_allowed(
        current_stage=stage,
        active_bom=active,
        tracker_review_status=status,
        target_bom="BOM-003",
        bom_review_status=BOM_DRAFT,
    )
    upd, _ = build_bom_submitted_tracker_update(
        current_stage=stage,
        bom_name="BOM-003",
        revision_no=3,
        diff_summary="螺丝单耗调整",
        actor="struct@epower.local",
        actor_role="结构工程师",
        now=now,
    )
    status = upd["bom_review_status"]

    validate_bom_approve_allowed(
        current_stage=stage,
        active_bom=active,
        tracker_review_status=status,
        target_bom="BOM-003",
        bom_review_status=BOM_PENDING_REVIEW,
    )
    upd, _ = build_bom_approved_tracker_update(
        current_stage=stage,
        bom_name="BOM-003",
        actor="lead@epower.local",
        actor_role="研发主管",
        now=now,
    )
    stage = upd["current_stage"]
    status = upd["bom_review_status"]

    assert stage == STAGE_PENDING_PR
    assert status == BOM_APPROVED
    with pytest.raises(ValueError, match="审核通过"):
        validate_bom_draft_allowed(
            current_stage=STAGE_PENDING_BOM,  # even if stage check weren't first
            active_bom=active,
            bom_review_status=BOM_APPROVED,
            target_bom="",
        )
    with pytest.raises(ValueError):
        validate_bom_draft_allowed(
            current_stage=stage,
            active_bom=active,
            bom_review_status=status,
            target_bom="BOM-003",
        )
