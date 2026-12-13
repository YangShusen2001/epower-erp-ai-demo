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
from epower_erp.controllers.common import apply_tracker_transition, resolve_actor_role
from epower_erp.rules.bom_review import (
    BOM_DRAFT,
    BOM_PENDING_REVIEW,
    BOM_REJECTED,
    build_bom_rejected_tracker_update,
    can_draft_bom,
    can_review_bom,
    compute_bom_version_diff,
    validate_bom_submit_for_review,
)
from epower_erp.rules.rbac import can_access_tracker_view
from epower_erp.rules.so_tracking import HistoryEntrySpec


def _get_bom_or_throw(bom_name: str) -> Any:
    if not frappe.db.exists("BOM", bom_name):
        frappe.throw(_("未找到物料清单（BOM）: {0}").format(bom_name), frappe.DoesNotExistError)
    return frappe.get_doc("BOM", bom_name)


def _get_tracker_or_throw(tracker_name: str) -> Any:
    if not frappe.db.exists("SO Line Tracker", tracker_name):
        frappe.throw(
            _("未找到销售订单行追踪记录: {0}").format(tracker_name),
            frappe.DoesNotExistError,
        )
    return frappe.get_doc("SO Line Tracker", tracker_name)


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

    tracker = _get_tracker_or_throw(tracker_name)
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
    if bom.get("epower_bom_review_status") == BOM_REJECTED:
        frappe.throw(
            _("已驳回的历史 BOM 不可直接重新提交，请编辑系统生成的修订草稿"),
            frappe.ValidationError,
        )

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
    bom.epower_revision_note = effective_note
    bom.epower_bom_review_status = BOM_PENDING_REVIEW
    bom.save()

    diff_summary = compute_diff_summary_against_previous(bom)
    tracker_name = bom.get("epower_so_line_tracker")
    if tracker_name and frappe.db.exists("SO Line Tracker", tracker_name):
        tracker = frappe.get_doc("SO Line Tracker", tracker_name)
        actor_role = resolve_actor_role(user, preferred_role="结构工程师")
        tracker.active_bom = bom.name
        tracker.bom_review_status = BOM_PENDING_REVIEW
        tracker.current_owner_roles = "研发主管"
        tracker.blocking_reason = f"BOM {bom.name}（第 {revision_no} 版）待研发主管审核"
        tracker.append(
            "bom_review_logs",
            {
                "bom_name": bom.name,
                "revision_no": revision_no,
                "action": "提交审核",
                "actor": user,
                "action_time": now,
                "reason_or_note": effective_note or "初版提交审核",
                "diff_summary": diff_summary,
                "items_snapshot_json": serialize_snapshots_json(snapshots),
            },
        )
        tracker.append(
            "history",
            asdict(
                HistoryEntrySpec(
                    event_time=now,
                    event_type="提交BOM审核",
                    from_stage=str(tracker.get("current_stage") or ""),
                    to_stage=str(tracker.get("current_stage") or ""),
                    actor=user,
                    actor_role=actor_role,
                    note=f"提交 {bom.name}（V{revision_no}）审核；{diff_summary}",
                )
            ),
        )
        tracker.save(ignore_permissions=True)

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
    if not cleaned_reason:
        frappe.throw(_("驳回物料清单（BOM）必须填写驳回原因"), frappe.ValidationError)

    bom = _get_bom_or_throw(bom_name)
    if bom.docstatus != 0:
        frappe.throw(_("仅草稿/待审核状态的物料清单（BOM）可执行驳回"), frappe.ValidationError)
    if bom.get("epower_bom_review_status") == BOM_REJECTED:
        frappe.throw(_("该版本物料清单（BOM）已被驳回，请勿重复驳回"), frappe.ValidationError)

    now = now_datetime()
    old_rev = int(bom.get("epower_revision_no") or 1)
    snapshots = bom_items_to_snapshots(bom)
    diff_summary = compute_diff_summary_against_previous(bom)

    bom.flags.epower_marking_rejected = True
    bom.flags.epower_skip_tracker_sync = True
    bom.epower_bom_review_status = BOM_REJECTED
    bom.epower_reject_reason = cleaned_reason
    bom.epower_rejected_by = user
    bom.epower_rejected_at = now
    bom.save(ignore_permissions=True)

    next_draft = frappe.get_doc(
        {
            "doctype": "BOM",
            "item": bom.item,
            "company": bom.company,
            "currency": bom.currency,
            "quantity": bom.quantity,
            "is_active": 1,
            "is_default": 0,
            "with_operations": 0,
            "rm_cost_as_per": bom.rm_cost_as_per or "Valuation Rate",
            "epower_so_line_tracker": bom.get("epower_so_line_tracker"),
            "epower_bom_review_status": BOM_DRAFT,
            "epower_revision_no": old_rev + 1,
            "epower_previous_bom": bom.name,
            "epower_reject_reason": cleaned_reason,
            "items": [
                {
                    "item_code": row.item_code,
                    "qty": row.qty,
                    "uom": row.uom,
                }
                for row in (bom.items or [])
            ],
        }
    )
    next_draft.flags.epower_skip_tracker_sync = True
    next_draft.insert(ignore_permissions=True)
    # Preserve original engineer as owner so no-self-approval rule still applies on next revision
    if bom.owner and bom.owner != next_draft.owner:
        next_draft.db_set("owner", bom.owner, update_modified=False)

    tracker_name = bom.get("epower_so_line_tracker")
    if tracker_name and frappe.db.exists("SO Line Tracker", tracker_name):
        tracker = frappe.get_doc("SO Line Tracker", tracker_name)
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
        tracker.append(
            "bom_review_logs",
            {
                "bom_name": bom.name,
                "revision_no": old_rev,
                "action": "驳回",
                "actor": user,
                "action_time": now,
                "reason_or_note": cleaned_reason,
                "diff_summary": diff_summary,
                "items_snapshot_json": serialize_snapshots_json(snapshots),
            },
        )
        tracker.save(ignore_permissions=True)

    return {
        "rejected_bom": bom.name,
        "next_draft_bom": next_draft.name,
        "next_revision_no": old_rev + 1,
        "reject_reason": cleaned_reason,
    }


@frappe.whitelist()
def get_bom_version_diff(
    bom_name: str,
    previous_bom_name: str | None = None,
) -> dict[str, Any]:
    """Return structured added/removed/qty-changed comparison vs previous BOM version."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_access_tracker_view(roles, user=user):
        frappe.throw(_("无权查看物料清单（BOM）版本差异"), frappe.PermissionError)

    curr_bom = _get_bom_or_throw(bom_name)
    prev_name = previous_bom_name or curr_bom.get("epower_previous_bom") or ""
    curr_snapshots = bom_items_to_snapshots(curr_bom)
    prev_snapshots = (
        bom_items_to_snapshots(_get_bom_or_throw(prev_name))
        if prev_name and frappe.db.exists("BOM", prev_name)
        else []
    )
    diff = compute_bom_version_diff(prev_snapshots, curr_snapshots)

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
        "added": [asdict(item) for item in diff.added],
        "removed": [asdict(item) for item in diff.removed],
        "changed": [asdict(item) for item in diff.changed],
        "unchanged_count": diff.unchanged_count,
        "summary": diff.summary,
        "history_logs": logs,
    }
