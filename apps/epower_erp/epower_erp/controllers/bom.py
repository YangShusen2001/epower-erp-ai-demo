from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any

import frappe
from frappe import _
from frappe.utils import now_datetime

from epower_erp.controllers.common import (
    append_bom_review_log,
    apply_tracker_transition,
    publish_tracker_update,
    resolve_actor_role,
)
from epower_erp.controllers.reminders import sync_timers_for_tracker
from epower_erp.rules.bom_review import (
    BOM_ACTION_APPROVE,
    BOM_APPROVED,
    BOM_DRAFT,
    BOM_EDITABLE_STAGES,
    BOM_REJECTED,
    BOMItemSnapshot,
    build_bom_approved_tracker_update,
    can_draft_bom,
    can_review_bom,
    compute_bom_version_diff,
    validate_bom_approval_prerequisites,
    validate_bom_approve_allowed,
    validate_bom_approver,
    validate_bom_draft_allowed,
    validate_bom_not_rejected,
    validate_bom_submit_for_review,
)
from epower_erp.rules.rbac import BUSINESS_ROLES


def bom_items_to_snapshots(bom_doc: Any) -> list[BOMItemSnapshot]:
    """Convert a Frappe BOM document's items child table into pure snapshots."""
    snapshots: list[BOMItemSnapshot] = []
    for row in bom_doc.get("items") or []:
        raw_stock_qty = row.get("stock_qty")
        stock_qty = (
            float(raw_stock_qty)
            if raw_stock_qty not in (None, "") and float(raw_stock_qty or 0) > 0
            else None
        )
        snapshots.append(
            BOMItemSnapshot(
                item_code=str(row.get("item_code") or ""),
                item_name=str(row.get("item_name") or row.get("item_code") or ""),
                qty=float(row.get("qty") or 0),
                uom=str(row.get("uom") or row.get("stock_uom") or ""),
                conversion_factor=float(row.get("conversion_factor") or 1.0),
                stock_qty=stock_qty,
                stock_uom=str(row.get("stock_uom") or row.get("uom") or ""),
            )
        )
    return snapshots


def serialize_snapshots_json(snapshots: list[BOMItemSnapshot]) -> str:
    """Serialize BOMItemSnapshot list to stable JSON for audit logs."""
    return json.dumps([asdict(item) for item in snapshots], ensure_ascii=False)


def compute_diff_summary_against_previous(bom_doc: Any) -> str:
    """Return a concise Chinese diff summary against epower_previous_bom if present."""
    prev_name = bom_doc.get("epower_previous_bom")
    if not prev_name or not frappe.db.exists("BOM", prev_name):
        return "初版提交"
    prev_doc = frappe.get_doc("BOM", prev_name)
    diff = compute_bom_version_diff(
        bom_items_to_snapshots(prev_doc),
        bom_items_to_snapshots(bom_doc),
        previous_bom_qty=float(prev_doc.get("quantity") or 1.0),
        current_bom_qty=float(bom_doc.get("quantity") or 1.0),
    )
    return diff.summary


def on_bom_validate(doc: Any, method: str | None = None) -> None:
    """Guard draft BOM edits on tracked SO lines and keep rejected revisions immutable."""
    tracker_name = doc.get("epower_so_line_tracker")
    if not tracker_name or doc.docstatus != 0:
        return

    user = frappe.session.user or "Administrator"
    roles = frappe.get_roles(user)
    if not (can_draft_bom(roles, user=user) or can_review_bom(roles, user=user)):
        frappe.throw(
            _("仅结构工程师、研发主管或管理员可维护关联追踪行的物料清单（BOM）"),
            frappe.PermissionError,
        )

    if (
        doc.get("epower_bom_review_status") == BOM_REJECTED
        and not getattr(doc.flags, "epower_marking_rejected", False)
    ):
        frappe.throw(
            _("已驳回的历史 BOM 版本不可直接修改，请在系统生成的新修订草稿版本中编辑"),
            frappe.ValidationError,
        )

    if (
        not getattr(doc.flags, "epower_review_transition", False)
        and not getattr(doc.flags, "epower_marking_rejected", False)
        and frappe.db.exists("SO Line Tracker", tracker_name)
    ):
        tracker_info = frappe.db.get_value(
            "SO Line Tracker",
            tracker_name,
            ["current_stage", "active_bom", "bom_review_status"],
            as_dict=True,
        )
        if tracker_info:
            try:
                validate_bom_draft_allowed(
                    current_stage=str(tracker_info.get("current_stage") or ""),
                    active_bom=str(tracker_info.get("active_bom") or ""),
                    bom_review_status=str(tracker_info.get("bom_review_status") or ""),
                    target_bom="" if doc.is_new() else str(doc.name or ""),
                    target_bom_status=str(doc.get("epower_bom_review_status") or BOM_DRAFT),
                    is_rejection_clone=bool(
                        getattr(doc.flags, "epower_is_rejection_clone", False)
                    ),
                )
            except ValueError as exc:
                frappe.throw(_(str(exc)), frappe.ValidationError)

    if not doc.get("epower_revision_no"):
        doc.epower_revision_no = 1
    if not doc.get("epower_bom_review_status"):
        doc.epower_bom_review_status = BOM_DRAFT


def on_bom_update(doc: Any, method: str | None = None) -> None:
    """Link draft BOM back onto SO Line Tracker when created or edited."""
    tracker_name = doc.get("epower_so_line_tracker")
    if not tracker_name or doc.docstatus != 0:
        return
    if getattr(doc.flags, "epower_skip_tracker_sync", False):
        return
    if doc.get("epower_bom_review_status") == BOM_REJECTED:
        return
    if not frappe.db.exists("SO Line Tracker", tracker_name):
        return

    tracker_info = frappe.db.get_value(
        "SO Line Tracker",
        tracker_name,
        ["current_stage", "active_bom", "bom_review_status"],
        as_dict=True,
    )
    if not tracker_info:
        return
    if tracker_info.get("current_stage") not in BOM_EDITABLE_STAGES:
        return
    if tracker_info.get("bom_review_status") == BOM_APPROVED:
        return
    existing_active = tracker_info.get("active_bom")
    if existing_active and existing_active != doc.name:
        return

    updates: dict[str, Any] = {"active_bom": doc.name}
    if tracker_info.get("bom_review_status") in (None, "", "未开始"):
        updates["bom_review_status"] = BOM_DRAFT
    frappe.db.set_value("SO Line Tracker", tracker_name, updates)
    sync_timers_for_tracker(frappe.get_doc("SO Line Tracker", tracker_name))


def on_bom_before_submit(doc: Any, method: str | None = None) -> None:
    """Hard gate: block BOM approval unless role, no-self-approval, and R&D release pass."""
    user = frappe.session.user or "Administrator"
    roles = frappe.get_roles(user)
    tracker_name = doc.get("epower_so_line_tracker")

    if tracker_name or any(role in BUSINESS_ROLES for role in roles):
        try:
            validate_bom_approver(
                actor=user,
                actor_roles=roles,
                bom_owner=str(doc.get("owner") or ""),
            )
        except PermissionError as exc:
            frappe.throw(_(str(exc)), frappe.PermissionError)

    if not tracker_name:
        return

    if not frappe.db.exists("SO Line Tracker", tracker_name):
        frappe.throw(_("未找到关联的销售订单行追踪记录: {0}").format(tracker_name))

    tracker = frappe.get_doc("SO Line Tracker", tracker_name)
    try:
        validate_bom_not_rejected(str(doc.get("epower_bom_review_status") or ""))
        validate_bom_approve_allowed(
            current_stage=str(tracker.get("current_stage") or ""),
            active_bom=str(tracker.get("active_bom") or ""),
            tracker_review_status=str(tracker.get("bom_review_status") or ""),
            target_bom=str(doc.name or ""),
            bom_review_status=str(doc.get("epower_bom_review_status") or ""),
        )
        validate_bom_approval_prerequisites(
            spec_status=str(tracker.get("spec_confirm_status") or ""),
            sample_status=str(tracker.get("sample_confirm_status") or ""),
            material_release_status=str(tracker.get("material_release_status") or ""),
            current_stage=str(tracker.get("current_stage") or ""),
        )
        validate_bom_submit_for_review(
            revision_no=int(doc.get("epower_revision_no") or 1),
            revision_note=str(doc.get("epower_revision_note") or ""),
            items=bom_items_to_snapshots(doc),
        )
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)


def on_bom_submit(doc: Any, method: str | None = None) -> None:
    """Record approval metadata and transition SO Line Tracker to 待采购请购."""
    user = frappe.session.user or "Administrator"
    now = now_datetime()
    doc.db_set("epower_bom_review_status", BOM_APPROVED)
    doc.db_set("epower_approved_by", user)
    doc.db_set("epower_approved_at", now)

    tracker_name = doc.get("epower_so_line_tracker")
    if not tracker_name or not frappe.db.exists("SO Line Tracker", tracker_name):
        return

    tracker = frappe.get_doc("SO Line Tracker", tracker_name)
    actor_role = resolve_actor_role(user, preferred_role="研发主管")
    updates, history = build_bom_approved_tracker_update(
        current_stage=str(tracker.get("current_stage") or ""),
        bom_name=doc.name,
        actor=user,
        actor_role=actor_role,
        now=now,
    )
    apply_tracker_transition(tracker, updates, history)

    snapshots = bom_items_to_snapshots(doc)
    append_bom_review_log(
        tracker,
        bom_name=doc.name,
        revision_no=int(doc.get("epower_revision_no") or 1),
        action=BOM_ACTION_APPROVE,
        actor=user,
        action_time=now,
        reason_or_note=str(doc.get("epower_revision_note") or BOM_ACTION_APPROVE),
        diff_summary=compute_diff_summary_against_previous(doc),
        items_snapshot_json=serialize_snapshots_json(snapshots),
    )
    tracker.save(ignore_permissions=True)
    publish_tracker_update(tracker.name)
