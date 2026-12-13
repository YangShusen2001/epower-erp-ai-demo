from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from epower_erp.rules.rbac import ADMIN_ROLES, has_any_role
from epower_erp.rules.so_tracking import (
    CONFIRM_APPROVED,
    CONFIRM_PENDING,
    STAGE_CANCELLED,
    STAGE_PARALLEL_RD,
    STAGE_PENDING_BOM,
    STAGE_PENDING_RELEASE,
    HistoryEntrySpec,
)

ALLOWED_ATTACHMENT_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".png", ".jpg", ".jpeg"})

RELEASE_PENDING = "待放行"
RELEASE_APPROVED = "已放行"
RELEASE_RETURNED = "已退回"

RETURN_TARGETS: frozenset[str] = frozenset({"spec", "sample", "both"})

SPEC_ROLES: frozenset[str] = frozenset({"研发工程"}) | ADMIN_ROLES
SAMPLE_ROLES: frozenset[str] = frozenset({"研发项目"}) | ADMIN_ROLES
RELEASE_ROLES: frozenset[str] = frozenset({"工程文员"}) | ADMIN_ROLES


def can_submit_spec_confirmation(roles: Iterable[str], user: str | None = None) -> bool:
    """Return True if user is authorized to submit 符方 confirmation."""
    return has_any_role(roles, SPEC_ROLES, user=user)


def can_submit_sample_confirmation(roles: Iterable[str], user: str | None = None) -> bool:
    """Return True if user is authorized to submit 样板确认."""
    return has_any_role(roles, SAMPLE_ROLES, user=user)


def can_manage_material_release(roles: Iterable[str], user: str | None = None) -> bool:
    """Return True if user is authorized to execute or return 物料放行."""
    return has_any_role(roles, RELEASE_ROLES, user=user)


def validate_attachment_filename(filename: str) -> str:
    """Validate attachment filename and return normalized lowercase extension."""
    cleaned = filename.strip()
    if not cleaned:
        raise ValueError("附件文件名不能为空")
    ext = Path(cleaned).suffix.lower()
    if ext not in ALLOWED_ATTACHMENT_EXTENSIONS:
        raise ValueError(f"仅支持上传 PDF/PNG/JPEG 格式附件，不支持：{ext or '无扩展名'}")
    return ext


def apply_parallel_confirmation(
    *,
    current_stage: str,
    spec_status: str,
    sample_status: str,
    kind: Literal["spec", "sample"],
    remark: str,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Apply 符方 or 样板确认 and advance to 待物料放行 once both are approved."""
    if current_stage == STAGE_CANCELLED:
        raise ValueError("销售订单已取消，无法提交研发确认")
    if current_stage not in (STAGE_PARALLEL_RD, STAGE_PENDING_RELEASE):
        raise ValueError(f"当前阶段为「{current_stage}」，不可变更前期研发确认状态")

    updates: dict[str, Any] = {}
    if kind == "spec":
        next_spec = CONFIRM_APPROVED
        next_sample = sample_status
        updates.update(
            {
                "spec_confirm_status": CONFIRM_APPROVED,
                "spec_confirmed_by": actor,
                "spec_confirmed_at": now,
                "spec_confirm_remark": remark.strip(),
            }
        )
        event_type = "提交符方确认"
    else:
        next_spec = spec_status
        next_sample = CONFIRM_APPROVED
        updates.update(
            {
                "sample_confirm_status": CONFIRM_APPROVED,
                "sample_confirmed_by": actor,
                "sample_confirmed_at": now,
                "sample_confirm_remark": remark.strip(),
            }
        )
        event_type = "提交样板确认"

    if next_spec == CONFIRM_APPROVED and next_sample == CONFIRM_APPROVED:
        to_stage = STAGE_PENDING_RELEASE
        updates.update(
            {
                "current_stage": to_stage,
                "material_release_status": RELEASE_PENDING,
                "blocking_reason": "等待工程文员执行物料放行",
                "current_owner_roles": "工程文员",
                "stage_entered_at": now,
            }
        )
    elif next_spec == CONFIRM_APPROVED:
        to_stage = STAGE_PARALLEL_RD
        updates.update(
            {
                "current_stage": to_stage,
                "blocking_reason": "等待样板确认完成",
                "current_owner_roles": "研发项目",
            }
        )
    else:
        to_stage = STAGE_PARALLEL_RD
        updates.update(
            {
                "current_stage": to_stage,
                "blocking_reason": "等待符方完成",
                "current_owner_roles": "研发工程",
            }
        )

    history = HistoryEntrySpec(
        event_time=now,
        event_type=event_type,
        from_stage=current_stage,
        to_stage=to_stage,
        actor=actor,
        actor_role=actor_role,
        note=remark.strip() or f"{event_type}已通过",
    )
    return updates, history


def apply_material_release_approval(
    *,
    current_stage: str,
    spec_status: str,
    sample_status: str,
    note: str,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Enforce dual-confirmation gate and transition tracker to 待BOM起草与审核."""
    if current_stage == STAGE_CANCELLED:
        raise ValueError("销售订单已取消，禁止执行物料放行")
    if current_stage not in (STAGE_PARALLEL_RD, STAGE_PENDING_RELEASE):
        raise ValueError(f"当前阶段为「{current_stage}」，不可重复执行物料放行")

    missing: list[str] = []
    if spec_status != CONFIRM_APPROVED:
        missing.append("符方未通过")
    if sample_status != CONFIRM_APPROVED:
        missing.append("样板确认未通过")
    if missing:
        raise ValueError("禁止物料放行：" + "、".join(missing))

    updates: dict[str, Any] = {
        "current_stage": STAGE_PENDING_BOM,
        "material_release_status": RELEASE_APPROVED,
        "material_released_by": actor,
        "material_released_at": now,
        "material_release_reject_reason": "",
        "blocking_reason": "等待结构工程师起草并提交BOM审核",
        "current_owner_roles": "结构工程师",
        "stage_entered_at": now,
    }
    history = HistoryEntrySpec(
        event_time=now,
        event_type="执行物料放行",
        from_stage=current_stage,
        to_stage=STAGE_PENDING_BOM,
        actor=actor,
        actor_role=actor_role,
        note=note.strip() or "符方与样板确认均已通过，物料放行完成",
    )
    return updates, history


def apply_material_release_return(
    *,
    current_stage: str,
    reason: str,
    target: str,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Return task from material release back to R&D and reset targeted confirmation(s)."""
    if current_stage == STAGE_CANCELLED:
        raise ValueError("销售订单已取消，无法退回研发确认")
    if current_stage not in (STAGE_PARALLEL_RD, STAGE_PENDING_RELEASE):
        raise ValueError(f"当前阶段为「{current_stage}」，已进入下游阶段不可从物料放行节点退回")
    cleaned_reason = reason.strip()
    if not cleaned_reason:
        raise ValueError("退回给研发补做确认必须填写退回原因")
    if target not in RETURN_TARGETS:
        raise ValueError(f"不支持的退回目标: {target}")

    updates: dict[str, Any] = {
        "current_stage": STAGE_PARALLEL_RD,
        "material_release_status": RELEASE_RETURNED,
        "material_release_reject_reason": cleaned_reason,
        "blocking_reason": f"物料放行退回：{cleaned_reason}",
        "stage_entered_at": now,
    }

    if target in ("spec", "both"):
        updates.update(
            {
                "spec_confirm_status": CONFIRM_PENDING,
                "spec_confirmed_by": "",
                "spec_confirmed_at": None,
            }
        )
    if target in ("sample", "both"):
        updates.update(
            {
                "sample_confirm_status": CONFIRM_PENDING,
                "sample_confirmed_by": "",
                "sample_confirmed_at": None,
            }
        )

    owner_map = {
        "spec": "研发工程",
        "sample": "研发项目",
        "both": "研发工程, 研发项目",
    }
    updates["current_owner_roles"] = owner_map[target]

    history = HistoryEntrySpec(
        event_time=now,
        event_type="物料放行退回",
        from_stage=current_stage,
        to_stage=STAGE_PARALLEL_RD,
        actor=actor,
        actor_role=actor_role,
        note=f"退回目标[{owner_map[target]}]：{cleaned_reason}",
    )
    return updates, history
