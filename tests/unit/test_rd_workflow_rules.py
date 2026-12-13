from __future__ import annotations

from datetime import datetime

import pytest
from epower_erp.rules.rd_workflow import (
    RELEASE_APPROVED,
    RELEASE_PENDING,
    RELEASE_RETURNED,
    apply_material_release_approval,
    apply_material_release_return,
    apply_parallel_confirmation,
    can_manage_material_release,
    can_submit_sample_confirmation,
    can_submit_spec_confirmation,
    validate_attachment_filename,
)
from epower_erp.rules.so_tracking import (
    CONFIRM_APPROVED,
    CONFIRM_PENDING,
    STAGE_CANCELLED,
    STAGE_PARALLEL_RD,
    STAGE_PENDING_BOM,
    STAGE_PENDING_RELEASE,
)


def test_rd_role_guards_and_attachment_extension_validation() -> None:
    assert can_submit_spec_confirmation(["研发工程"], user="spec@epower.local") is True
    assert can_submit_spec_confirmation(["研发项目"], user="sample@epower.local") is False
    assert can_submit_sample_confirmation(["研发项目"], user="sample@epower.local") is True
    assert can_submit_sample_confirmation(["研发工程"], user="spec@epower.local") is False
    assert can_manage_material_release(["工程文员"], user="clerk@epower.local") is True
    assert can_manage_material_release(["结构工程师"], user="eng@epower.local") is False
    assert can_manage_material_release([], user="Administrator") is True

    assert validate_attachment_filename("spec-drawing.PDF") == ".pdf"
    assert validate_attachment_filename("sample_photo.png") == ".png"
    assert validate_attachment_filename("prototype.jpeg") == ".jpeg"
    with pytest.raises(ValueError, match="PDF/PNG/JPEG"):
        validate_attachment_filename("script.exe")
    with pytest.raises(ValueError, match="文件名"):
        validate_attachment_filename("   ")


def test_parallel_confirmations_advance_only_when_both_pass() -> None:
    t1 = datetime(2026, 12, 13, 17, 0, 0)
    updates_spec, hist_spec = apply_parallel_confirmation(
        current_stage=STAGE_PARALLEL_RD,
        spec_status=CONFIRM_PENDING,
        sample_status=CONFIRM_PENDING,
        kind="spec",
        remark="图纸公差符合要求",
        actor="spec@epower.local",
        actor_role="研发工程",
        now=t1,
    )
    assert updates_spec["spec_confirm_status"] == CONFIRM_APPROVED
    assert updates_spec["spec_confirm_remark"] == "图纸公差符合要求"
    assert updates_spec["current_stage"] == STAGE_PARALLEL_RD
    assert updates_spec["blocking_reason"] == "等待样板确认完成"
    assert updates_spec["current_owner_roles"] == "研发项目"
    assert hist_spec.to_stage == STAGE_PARALLEL_RD

    t2 = datetime(2026, 12, 13, 17, 15, 0)
    updates_both, hist_both = apply_parallel_confirmation(
        current_stage=updates_spec["current_stage"],
        spec_status=updates_spec["spec_confirm_status"],
        sample_status=CONFIRM_PENDING,
        kind="sample",
        remark="实物样板尺寸合格",
        actor="sample@epower.local",
        actor_role="研发项目",
        now=t2,
    )
    assert updates_both["sample_confirm_status"] == CONFIRM_APPROVED
    assert updates_both["current_stage"] == STAGE_PENDING_RELEASE
    assert updates_both["material_release_status"] == RELEASE_PENDING
    assert updates_both["current_owner_roles"] == "工程文员"
    assert hist_both.from_stage == STAGE_PARALLEL_RD
    assert hist_both.to_stage == STAGE_PENDING_RELEASE


def test_material_release_gate_and_return_to_rd() -> None:
    now = datetime(2026, 12, 13, 17, 20, 0)
    with pytest.raises(ValueError, match="样板确认"):
        apply_material_release_approval(
            current_stage=STAGE_PARALLEL_RD,
            spec_status=CONFIRM_APPROVED,
            sample_status=CONFIRM_PENDING,
            note="尝试提前放行",
            actor="clerk@epower.local",
            actor_role="工程文员",
            now=now,
        )

    with pytest.raises(ValueError, match="已取消"):
        apply_material_release_approval(
            current_stage=STAGE_CANCELLED,
            spec_status=CONFIRM_APPROVED,
            sample_status=CONFIRM_APPROVED,
            note="",
            actor="clerk@epower.local",
            actor_role="工程文员",
            now=now,
        )

    rel_updates, rel_hist = apply_material_release_approval(
        current_stage=STAGE_PENDING_RELEASE,
        spec_status=CONFIRM_APPROVED,
        sample_status=CONFIRM_APPROVED,
        note="资料齐全，正式放行",
        actor="clerk@epower.local",
        actor_role="工程文员",
        now=now,
    )
    assert rel_updates["current_stage"] == STAGE_PENDING_BOM
    assert rel_updates["material_release_status"] == RELEASE_APPROVED
    assert rel_updates["current_owner_roles"] == "结构工程师"
    assert rel_hist.to_stage == STAGE_PENDING_BOM

    with pytest.raises(ValueError, match="退回原因"):
        apply_material_release_return(
            current_stage=STAGE_PENDING_RELEASE,
            reason="   ",
            target="sample",
            actor="clerk@epower.local",
            actor_role="工程文员",
            now=now,
        )

    ret_updates, ret_hist = apply_material_release_return(
        current_stage=STAGE_PENDING_RELEASE,
        reason="样板表面氧化照片不清晰，请重新打样确认",
        target="sample",
        actor="clerk@epower.local",
        actor_role="工程文员",
        now=now,
    )
    assert ret_updates["current_stage"] == STAGE_PARALLEL_RD
    assert ret_updates["material_release_status"] == RELEASE_RETURNED
    assert ret_updates["sample_confirm_status"] == CONFIRM_PENDING
    assert "spec_confirm_status" not in ret_updates
    assert ret_updates["current_owner_roles"] == "研发项目"
    assert "样板表面氧化照片不清晰" in ret_updates["blocking_reason"]
    assert ret_hist.to_stage == STAGE_PARALLEL_RD

    with pytest.raises(ValueError, match="不可重复执行物料放行"):
        apply_material_release_approval(
            current_stage=STAGE_PENDING_BOM,
            spec_status=CONFIRM_APPROVED,
            sample_status=CONFIRM_APPROVED,
            note="",
            actor="clerk@epower.local",
            actor_role="工程文员",
            now=now,
        )

    for invalid_stage in (STAGE_PARALLEL_RD, STAGE_PENDING_BOM):
        with pytest.raises(ValueError, match="仅允许在「待物料放行」阶段执行物料退回"):
            apply_material_release_return(
                current_stage=invalid_stage,
                reason="尝试越界退回",
                target="both",
                actor="clerk@epower.local",
                actor_role="工程文员",
                now=now,
            )
