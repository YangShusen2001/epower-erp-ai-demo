from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from epower_erp.rules.rbac import ADMIN_ROLES, has_any_role
from epower_erp.rules.rd_workflow import RELEASE_APPROVED
from epower_erp.rules.so_tracking import (
    CONFIRM_APPROVED,
    STAGE_CANCELLED,
    STAGE_PARALLEL_RD,
    STAGE_PENDING_BOM,
    STAGE_PENDING_PR,
    STAGE_PENDING_RELEASE,
    HistoryEntrySpec,
)

BOM_DRAFT = "草稿"
BOM_PENDING_REVIEW = "待审核"
BOM_APPROVED = "已通过"
BOM_REJECTED = "已驳回"

BOM_ACTION_SUBMIT = "提交审核"
BOM_ACTION_REJECT = "驳回"
BOM_ACTION_APPROVE = "审核通过"

BOM_DRAFT_ROLES: frozenset[str] = frozenset({"结构工程师"}) | ADMIN_ROLES
BOM_REVIEW_ROLES: frozenset[str] = frozenset({"研发主管"}) | ADMIN_ROLES


@dataclass(frozen=True)
class BOMItemSnapshot:
    """Normalized BOM component line for version snapshots and diffs."""

    item_code: str
    item_name: str
    qty: float
    uom: str


@dataclass(frozen=True)
class BOMQtyChange:
    """Quantity change for an item present in both adjacent BOM versions."""

    item_code: str
    item_name: str
    old_qty: float
    new_qty: float
    delta: float
    uom: str


@dataclass(frozen=True)
class BOMVersionDiff:
    """Structured comparison between a previous BOM version and the current version."""

    added: tuple[BOMItemSnapshot, ...]
    removed: tuple[BOMItemSnapshot, ...]
    changed: tuple[BOMQtyChange, ...]
    unchanged_count: int
    summary: str


def can_draft_bom(roles: Iterable[str], user: str | None = None) -> bool:
    """Return True if user holds 结构工程师 or admin role."""
    return has_any_role(roles, BOM_DRAFT_ROLES, user=user)


def can_review_bom(roles: Iterable[str], user: str | None = None) -> bool:
    """Return True if user holds 研发主管 or admin role."""
    return has_any_role(roles, BOM_REVIEW_ROLES, user=user)


def validate_bom_approver(
    *,
    actor: str,
    actor_roles: Iterable[str],
    bom_owner: str,
) -> None:
    """Enforce 研发主管 approval role and forbid 结构工程师 from self-approving own BOM."""
    roles_set = set(actor_roles)
    if not can_review_bom(roles_set, user=actor):
        raise PermissionError("仅研发主管或系统管理员可审核通过物料清单（BOM）")
    if (
        actor != "Administrator"
        and bom_owner
        and actor == bom_owner
        and "结构工程师" in roles_set
    ):
        raise PermissionError("结构工程师不可审核通过自己创建的物料清单（BOM）")


def validate_bom_approval_prerequisites(
    *,
    spec_status: str,
    sample_status: str,
    material_release_status: str,
    current_stage: str,
) -> None:
    """Block BOM approval unless 符方, 样板确认, and 物料放行 have all passed."""
    if current_stage == STAGE_CANCELLED:
        raise ValueError("无法审核通过物料清单（BOM）：关联销售订单已取消")

    unmet: list[str] = []
    if spec_status != CONFIRM_APPROVED:
        unmet.append("符方未通过")
    if sample_status != CONFIRM_APPROVED:
        unmet.append("样板确认未通过")
    if material_release_status != RELEASE_APPROVED:
        unmet.append("物料放行未完成")

    if unmet:
        raise ValueError("无法审核通过物料清单（BOM）：" + "、".join(unmet))


def validate_bom_not_rejected(review_status: str) -> None:
    """Block approving or submitting an already-rejected historical BOM revision."""
    if review_status == BOM_REJECTED:
        raise ValueError("已驳回的历史物料清单（BOM）版本不可审核通过，请审核最新修订版本")


def validate_bom_submit_for_review(
    *,
    revision_no: int,
    revision_note: str,
    items: Sequence[BOMItemSnapshot],
) -> None:
    """Validate BOM items and require revision notes when resubmitting after rejection."""
    if not items:
        raise ValueError("物料清单（BOM）至少需要包含一条子物料明细")
    for item in items:
        if not item.item_code.strip():
            raise ValueError("子物料编码不能为空")
        if item.qty <= 0:
            raise ValueError(f"子物料 {item.item_code} 的单耗必须大于 0")
    if revision_no > 1 and not revision_note.strip():
        raise ValueError("驳回后修订重新提交必须填写改动说明")


def _aggregate_items(items: Sequence[BOMItemSnapshot]) -> dict[str, BOMItemSnapshot]:
    aggregated: dict[str, BOMItemSnapshot] = {}
    for item in items:
        code = item.item_code.strip()
        if code in aggregated:
            prev = aggregated[code]
            aggregated[code] = BOMItemSnapshot(
                item_code=code,
                item_name=prev.item_name or item.item_name,
                qty=round(prev.qty + float(item.qty), 6),
                uom=prev.uom or item.uom,
            )
        else:
            aggregated[code] = BOMItemSnapshot(
                item_code=code,
                item_name=item.item_name or code,
                qty=round(float(item.qty), 6),
                uom=item.uom,
            )
    return aggregated


def compute_bom_version_diff(
    previous_items: Sequence[BOMItemSnapshot],
    current_items: Sequence[BOMItemSnapshot],
) -> BOMVersionDiff:
    """Compute added, removed, and quantity-changed items between two BOM versions."""
    prev_map = _aggregate_items(previous_items)
    curr_map = _aggregate_items(current_items)

    added: list[BOMItemSnapshot] = []
    removed: list[BOMItemSnapshot] = []
    changed: list[BOMQtyChange] = []
    unchanged_count = 0

    for code in sorted(curr_map):
        curr = curr_map[code]
        if code not in prev_map:
            added.append(curr)
            continue
        prev = prev_map[code]
        delta = round(curr.qty - prev.qty, 6)
        if abs(delta) > 1e-9:
            changed.append(
                BOMQtyChange(
                    item_code=code,
                    item_name=curr.item_name or prev.item_name,
                    old_qty=prev.qty,
                    new_qty=curr.qty,
                    delta=delta,
                    uom=curr.uom or prev.uom,
                )
            )
        else:
            unchanged_count += 1

    for code in sorted(prev_map):
        if code not in curr_map:
            removed.append(prev_map[code])

    parts: list[str] = []
    if added:
        parts.append(f"新增 {len(added)} 项")
    if removed:
        parts.append(f"删除 {len(removed)} 项")
    if changed:
        parts.append(f"单耗变更 {len(changed)} 项")
    summary = "，".join(parts) if parts else "与上一版本明细无变化"

    return BOMVersionDiff(
        added=tuple(added),
        removed=tuple(removed),
        changed=tuple(changed),
        unchanged_count=unchanged_count,
        summary=summary,
    )


def build_bom_submitted_tracker_update(
    *,
    current_stage: str,
    bom_name: str,
    revision_no: int,
    diff_summary: str,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Return SO Line Tracker updates and history row when a BOM is submitted for review."""
    updates: dict[str, Any] = {
        "active_bom": bom_name,
        "bom_review_status": BOM_PENDING_REVIEW,
    }
    if current_stage not in (STAGE_PARALLEL_RD, STAGE_PENDING_RELEASE):
        updates.update(
            {
                "current_owner_roles": "研发主管",
                "blocking_reason": f"BOM {bom_name}（第 {revision_no} 版）待研发主管审核",
            }
        )
    history = HistoryEntrySpec(
        event_time=now,
        event_type="提交BOM审核",
        from_stage=current_stage,
        to_stage=current_stage,
        actor=actor,
        actor_role=actor_role,
        note=f"提交 {bom_name}（V{revision_no}）审核；{diff_summary}",
    )
    return updates, history


def build_bom_rejected_tracker_update(
    *,
    current_stage: str,
    rejected_bom: str,
    next_draft_bom: str,
    reject_reason: str,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Return SO Line Tracker updates and history row when a BOM is rejected."""
    cleaned_reason = reject_reason.strip()
    if not cleaned_reason:
        raise ValueError("驳回物料清单（BOM）必须填写驳回原因")

    pre_release = current_stage in (STAGE_PARALLEL_RD, STAGE_PENDING_RELEASE)
    target_stage = current_stage if pre_release else STAGE_PENDING_BOM
    updates: dict[str, Any] = {
        "current_stage": target_stage,
        "bom_review_status": BOM_REJECTED,
        "active_bom": next_draft_bom,
    }
    if not pre_release:
        updates.update(
            {
                "blocking_reason": f"BOM 审核驳回：{cleaned_reason}",
                "current_owner_roles": "结构工程师",
                "stage_entered_at": now,
            }
        )
    history = HistoryEntrySpec(
        event_time=now,
        event_type="BOM审核驳回",
        from_stage=current_stage,
        to_stage=target_stage,
        actor=actor,
        actor_role=actor_role,
        note=f"驳回 {rejected_bom}，生成修订草稿 {next_draft_bom}；原因：{cleaned_reason}",
    )
    return updates, history


def build_bom_approved_tracker_update(
    *,
    current_stage: str,
    bom_name: str,
    actor: str,
    actor_role: str,
    now: datetime,
) -> tuple[dict[str, Any], HistoryEntrySpec]:
    """Return SO Line Tracker updates and history row when a BOM is approved."""
    updates: dict[str, Any] = {
        "current_stage": STAGE_PENDING_PR,
        "bom_review_status": BOM_APPROVED,
        "active_bom": bom_name,
        "blocking_reason": "等待计划员生成采购请购单（PR）",
        "current_owner_roles": "计划员",
        "stage_entered_at": now,
    }
    history = HistoryEntrySpec(
        event_time=now,
        event_type="BOM审核通过",
        from_stage=current_stage,
        to_stage=STAGE_PENDING_PR,
        actor=actor,
        actor_role=actor_role,
        note=f"BOM {bom_name} 审核通过，流转至待采购请购",
    )
    return updates, history
