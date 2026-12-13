from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any

import frappe
from frappe import _
from frappe.utils import now_datetime

from epower_erp.controllers.bom import (
    bom_items_to_snapshots,
    compute_diff_summary_against_previous,
    serialize_snapshots_json,
)
from epower_erp.controllers.common import (
    append_bom_review_log,
    apply_tracker_transition,
    get_tracker_or_throw,
    publish_tracker_update,
    resolve_actor_role,
)
from epower_erp.rules.bom_review import (
    BOM_ACTION_REJECT,
    BOM_ACTION_SUBMIT,
    BOM_DRAFT,
    BOM_PENDING_REVIEW,
    BOM_REJECTED,
    build_bom_rejected_tracker_update,
    build_bom_submitted_tracker_update,
    can_draft_bom,
    can_review_bom,
    compute_bom_version_diff,
    validate_bom_approve_allowed,
    validate_bom_approver,
    validate_bom_draft_allowed,
    validate_bom_not_rejected,
    validate_bom_reject_allowed,
    validate_bom_submit_allowed,
    validate_bom_submit_for_review,
)
from epower_erp.rules.rbac import can_access_tracker_view


def _get_bom_or_throw(bom_name: str) -> Any:
    if not frappe.db.exists("BOM", bom_name):
        frappe.throw(_("未找到物料清单（BOM）: {0}").format(bom_name), frappe.DoesNotExistError)
    return frappe.get_doc("BOM", bom_name)


def _parse_items_arg(items: str | list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if items is None:
        return []
    if isinstance(items, str):
        parsed = json.loads(items)
        return [dict(row) for row in parsed] if isinstance(parsed, list) else []
    return [dict(row) for row in items]


def _default_company_and_currency() -> tuple[str, str]:
    company = (
        frappe.defaults.get_global_default("company")
        or frappe.db.get_value("Company", {}, "name")
        or ""
    )
    if not company:
        frappe.throw(_("系统中尚未配置默认公司，请先创建公司"), frappe.ValidationError)
    currency = str(frappe.db.get_value("Company", company, "default_currency") or "CNY")
    return str(company), currency


def _copy_bom_attachments(source_bom: str, target_bom: str) -> None:
    attached_files = frappe.get_all(
        "File",
        filters={"attached_to_doctype": "BOM", "attached_to_name": source_bom},
        fields=["file_name", "file_url", "is_private", "folder", "attached_to_field"],
        order_by="creation asc",
    )
    for item in attached_files:
        file_doc = frappe.get_doc(
            {
                "doctype": "File",
                "file_name": item.get("file_name"),
                "file_url": item.get("file_url"),
                "is_private": item.get("is_private"),
                "folder": item.get("folder"),
                "attached_to_doctype": "BOM",
                "attached_to_name": target_bom,
                "attached_to_field": item.get("attached_to_field"),
            }
        )
        file_doc.flags.copy_from_existing_file = True
        file_doc.insert(ignore_permissions=True)


@frappe.whitelist()
def create_bom_draft_for_tracker(
    tracker_name: str,
    items: str | list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create a draft BOM linked to an SO Line Tracker (allowed before or after release)."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_draft_bom(roles, user=user):
        frappe.throw(_("仅结构工程师或管理员可起草物料清单（BOM）"), frappe.PermissionError)

    tracker = get_tracker_or_throw(tracker_name)
    try:
        validate_bom_draft_allowed(
            current_stage=str(tracker.get("current_stage") or ""),
            active_bom=str(tracker.get("active_bom") or ""),
            bom_review_status=str(tracker.get("bom_review_status") or ""),
            target_bom="",
        )
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)

    parsed_items = _parse_items_arg(items)
    if not parsed_items:
        frappe.throw(_("起草物料清单（BOM）至少需要一条子物料明细"), frappe.ValidationError)

    company, currency = _default_company_and_currency()
    bom_items = [
        {
            "item_code": row["item_code"],
            "qty": float(row.get("qty") or 1),
            **({"uom": row["uom"]} if row.get("uom") else {}),
        }
        for row in parsed_items
    ]

    bom = frappe.get_doc(
        {
            "doctype": "BOM",
            "item": tracker.item_code,
            "company": company,
            "currency": currency,
            "quantity": 1,
            "is_active": 1,
            "is_default": 0,
            "with_operations": 0,
            "rm_cost_as_per": "Valuation Rate",
            "epower_so_line_tracker": tracker.name,
            "epower_bom_review_status": BOM_DRAFT,
            "epower_revision_no": 1,
            "items": bom_items,
        }
    )
    bom.insert()
    return {
        "bom_name": bom.name,
        "tracker": tracker.name,
        "revision_no": int(bom.epower_revision_no or 1),
        "review_status": bom.epower_bom_review_status,
    }


@frappe.whitelist()
def submit_bom_for_review(bom_name: str, revision_note: str = "") -> dict[str, Any]:
    """Submit a draft BOM for 研发主管 review and log version diff summary."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_draft_bom(roles, user=user):
        frappe.throw(_("仅结构工程师或管理员可提交物料清单（BOM）审核"), frappe.PermissionError)

    bom = _get_bom_or_throw(bom_name)
    if bom.docstatus != 0:
        frappe.throw(_("该物料清单（BOM）已提交，无需重复发起审核"), frappe.ValidationError)

    tracker_name = bom.get("epower_so_line_tracker")
    tracker = get_tracker_or_throw(tracker_name) if tracker_name else None
    try:
        if tracker is not None:
            validate_bom_submit_allowed(
                current_stage=str(tracker.get("current_stage") or ""),
                active_bom=str(tracker.get("active_bom") or ""),
                tracker_review_status=str(tracker.get("bom_review_status") or ""),
                target_bom=bom.name,
                bom_review_status=str(bom.get("epower_bom_review_status") or BOM_DRAFT),
            )
        elif bom.get("epower_bom_review_status") == BOM_REJECTED:
            raise ValueError(
                "已驳回的历史物料清单（BOM）不可直接重新提交，请编辑系统生成的修订草稿"
            )
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)

    revision_no = int(bom.get("epower_revision_no") or 1)
    effective_note = revision_note.strip() or str(bom.get("epower_revision_note") or "").strip()
    snapshots = bom_items_to_snapshots(bom)

    try:
        validate_bom_submit_for_review(
            revision_no=revision_no,
            revision_note=effective_note,
            items=snapshots,
        )
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)

    now = now_datetime()
    bom.flags.epower_review_transition = True
    bom.epower_revision_note = effective_note
    bom.epower_bom_review_status = BOM_PENDING_REVIEW
    bom.save()

    diff_summary = compute_diff_summary_against_previous(bom)
    if tracker is not None:
        tracker.reload()
        actor_role = resolve_actor_role(user, preferred_role="结构工程师")
        updates, history = build_bom_submitted_tracker_update(
            current_stage=str(tracker.get("current_stage") or ""),
            bom_name=bom.name,
            revision_no=revision_no,
            diff_summary=diff_summary,
            actor=user,
            actor_role=actor_role,
            now=now,
        )
        apply_tracker_transition(tracker, updates, history)
        append_bom_review_log(
            tracker,
            bom_name=bom.name,
            revision_no=revision_no,
            action=BOM_ACTION_SUBMIT,
            actor=user,
            action_time=now,
            reason_or_note=effective_note or "初版提交审核",
            diff_summary=diff_summary,
            items_snapshot_json=serialize_snapshots_json(snapshots),
        )
        tracker.save(ignore_permissions=True)
        publish_tracker_update(tracker.name)

    return {
        "bom_name": bom.name,
        "review_status": BOM_PENDING_REVIEW,
        "revision_no": revision_no,
        "diff_summary": diff_summary,
    }


@frappe.whitelist()
def approve_bom(bom_name: str) -> dict[str, Any]:
    """Approve and submit a BOM through Frappe's before_submit hard gates."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_review_bom(roles, user=user):
        frappe.throw(_("仅研发主管或管理员可审核通过物料清单（BOM）"), frappe.PermissionError)

    bom = _get_bom_or_throw(bom_name)
    try:
        validate_bom_approver(
            actor=user,
            actor_roles=roles,
            bom_owner=str(bom.get("owner") or ""),
        )
    except PermissionError as exc:
        frappe.throw(_(str(exc)), frappe.PermissionError)

    if bom.docstatus != 0:
        frappe.throw(_("该物料清单（BOM）已提交，不可重复审核"), frappe.ValidationError)

    tracker_name = bom.get("epower_so_line_tracker")
    tracker = get_tracker_or_throw(tracker_name) if tracker_name else None
    try:
        validate_bom_not_rejected(str(bom.get("epower_bom_review_status") or ""))
        if tracker is not None:
            validate_bom_approve_allowed(
                current_stage=str(tracker.get("current_stage") or ""),
                active_bom=str(tracker.get("active_bom") or ""),
                tracker_review_status=str(tracker.get("bom_review_status") or ""),
                target_bom=bom.name,
                bom_review_status=str(bom.get("epower_bom_review_status") or ""),
            )
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)
    bom.flags.epower_review_transition = True
    bom.submit()
    return {
        "bom_name": bom.name,
        "docstatus": bom.docstatus,
        "review_status": bom.get("epower_bom_review_status"),
    }


@frappe.whitelist()
def reject_bom(bom_name: str, reject_reason: str) -> dict[str, Any]:
    """Reject a BOM with reason, preserve history, and create next-revision draft BOM."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_review_bom(roles, user=user):
        frappe.throw(_("仅研发主管或管理员可驳回物料清单（BOM）"), frappe.PermissionError)

    cleaned_reason = (reject_reason or "").strip()
    bom = _get_bom_or_throw(bom_name)
    if bom.docstatus != 0:
        frappe.throw(_("仅草稿/待审核状态的物料清单（BOM）可执行驳回"), frappe.ValidationError)

    tracker_name = bom.get("epower_so_line_tracker")
    tracker = get_tracker_or_throw(tracker_name) if tracker_name else None
    try:
        if tracker is not None:
            validate_bom_reject_allowed(
                current_stage=str(tracker.get("current_stage") or ""),
                active_bom=str(tracker.get("active_bom") or ""),
                tracker_review_status=str(tracker.get("bom_review_status") or ""),
                target_bom=bom.name,
                bom_review_status=str(bom.get("epower_bom_review_status") or ""),
                reject_reason=cleaned_reason,
            )
        else:
            if not cleaned_reason:
                raise ValueError("驳回物料清单（BOM）必须填写驳回原因")
            if bom.get("epower_bom_review_status") == BOM_REJECTED:
                raise ValueError("该版本物料清单（BOM）已被驳回，请勿重复驳回")
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)

    now = now_datetime()
    old_rev = int(bom.get("epower_revision_no") or 1)
    snapshots = bom_items_to_snapshots(bom)
    diff_summary = compute_diff_summary_against_previous(bom)

    bom.flags.epower_marking_rejected = True
    bom.flags.epower_review_transition = True
    bom.flags.epower_skip_tracker_sync = True
    bom.epower_bom_review_status = BOM_REJECTED
    bom.epower_reject_reason = cleaned_reason
    bom.epower_rejected_by = user
    bom.epower_rejected_at = now
    bom.save(ignore_permissions=True)

    next_draft = frappe.copy_doc(bom)
    next_draft.is_active = 1
    next_draft.is_default = 0
    next_draft.rm_cost_as_per = bom.rm_cost_as_per or "Valuation Rate"
    next_draft.epower_so_line_tracker = tracker_name
    next_draft.epower_bom_review_status = BOM_DRAFT
    next_draft.epower_revision_no = old_rev + 1
    next_draft.epower_previous_bom = bom.name
    next_draft.epower_reject_reason = cleaned_reason
    next_draft.epower_rejected_by = ""
    next_draft.epower_rejected_at = None
    next_draft.epower_revision_note = ""
    next_draft.flags.epower_skip_tracker_sync = True
    next_draft.flags.epower_is_rejection_clone = True
    next_draft.insert(ignore_permissions=True)
    # Preserve original engineer as owner so no-self-approval rule still applies on next revision
    if bom.owner and bom.owner != next_draft.owner:
        next_draft.db_set("owner", bom.owner, update_modified=False)
    _copy_bom_attachments(bom.name, next_draft.name)

    if tracker is not None:
        tracker.reload()
        actor_role = resolve_actor_role(user, preferred_role="研发主管")
        updates, history = build_bom_rejected_tracker_update(
            current_stage=str(tracker.get("current_stage") or ""),
            rejected_bom=bom.name,
            next_draft_bom=next_draft.name,
            reject_reason=cleaned_reason,
            actor=user,
            actor_role=actor_role,
            now=now,
        )
        apply_tracker_transition(tracker, updates, history)
        append_bom_review_log(
            tracker,
            bom_name=bom.name,
            revision_no=old_rev,
            action=BOM_ACTION_REJECT,
            actor=user,
            action_time=now,
            reason_or_note=cleaned_reason,
            diff_summary=diff_summary,
            items_snapshot_json=serialize_snapshots_json(snapshots),
        )
        tracker.save(ignore_permissions=True)
        publish_tracker_update(tracker.name)

    return {
        "rejected_bom": bom.name,
        "next_draft_bom": next_draft.name,
        "next_revision_no": old_rev + 1,
        "reject_reason": cleaned_reason,
    }


@frappe.whitelist()
def get_bom_version_diff(bom_name: str) -> dict[str, Any]:
    """Return structured added/removed/qty-changed comparison vs previous BOM version."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_access_tracker_view(roles, user=user):
        frappe.throw(_("无权查看物料清单（BOM）版本差异"), frappe.PermissionError)

    curr_bom = _get_bom_or_throw(bom_name)
    prev_name = curr_bom.get("epower_previous_bom") or ""
    prev_doc = (
        _get_bom_or_throw(prev_name)
        if prev_name and frappe.db.exists("BOM", prev_name)
        else None
    )
    curr_snapshots = bom_items_to_snapshots(curr_bom)
    prev_snapshots = bom_items_to_snapshots(prev_doc) if prev_doc is not None else []
    prev_bom_qty = float(prev_doc.get("quantity") or 1.0) if prev_doc is not None else 1.0
    curr_bom_qty = float(curr_bom.get("quantity") or 1.0)
    diff = compute_bom_version_diff(
        prev_snapshots,
        curr_snapshots,
        previous_bom_qty=prev_bom_qty,
        current_bom_qty=curr_bom_qty,
    )

    logs: list[dict[str, Any]] = []
    tracker_name = curr_bom.get("epower_so_line_tracker")
    if tracker_name and frappe.db.exists("SO Line Tracker", tracker_name):
        logs = frappe.get_all(
            "SO Line BOM Review Log",
            filters={"parent": tracker_name, "parenttype": "SO Line Tracker"},
            fields=[
                "bom_name",
                "revision_no",
                "action",
                "actor",
                "action_time",
                "reason_or_note",
                "diff_summary",
            ],
            order_by="action_time asc, idx asc",
        )

    return {
        "current_bom": curr_bom.name,
        "previous_bom": prev_name,
        "revision_no": int(curr_bom.get("epower_revision_no") or 1),
        "review_status": curr_bom.get("epower_bom_review_status") or BOM_DRAFT,
        "reject_reason": curr_bom.get("epower_reject_reason") or "",
        "revision_note": curr_bom.get("epower_revision_note") or "",
        "current_bom_qty": curr_bom_qty,
        "previous_bom_qty": prev_bom_qty,
        "current_bom_uom": str(curr_bom.get("uom") or ""),
        "added": [asdict(item) for item in diff.added],
        "removed": [asdict(item) for item in diff.removed],
        "changed": [asdict(item) for item in diff.changed],
        "unchanged_count": diff.unchanged_count,
        "summary": diff.summary,
        "history_logs": logs,
    }
