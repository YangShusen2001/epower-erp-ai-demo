from __future__ import annotations

import base64
from typing import Any, Literal

import frappe
from frappe import _
from frappe.utils import now_datetime

from epower_erp.controllers.common import apply_tracker_transition, resolve_actor_role
from epower_erp.rules.rbac import ADMIN_ROLES, has_any_role
from epower_erp.rules.rd_workflow import (
    apply_material_release_approval,
    apply_material_release_return,
    apply_parallel_confirmation,
    can_manage_material_release,
    can_submit_sample_confirmation,
    can_submit_spec_confirmation,
    validate_attachment_filename,
)

ATTACHMENT_UPLOAD_ROLES: frozenset[str] = (
    frozenset({"研发工程", "研发项目", "工程文员", "结构工程师", "研发主管"}) | ADMIN_ROLES
)


def _get_tracker_or_throw(tracker_name: str) -> Any:
    if not frappe.db.exists("SO Line Tracker", tracker_name):
        frappe.throw(
            _("未找到销售订单行追踪记录: {0}").format(tracker_name),
            frappe.DoesNotExistError,
        )
    return frappe.get_doc("SO Line Tracker", tracker_name)


def _save_native_attachment(
    *,
    tracker_name: str,
    filename: str,
    content_base64: str,
    prefix: str = "",
) -> dict[str, Any]:
    try:
        validate_attachment_filename(filename)
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)

    raw_b64 = content_base64.split(",", 1)[-1].strip()
    try:
        content_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception:
        frappe.throw(_("附件 Base64 内容格式无效"), frappe.ValidationError)

    final_name = f"{prefix}-{filename.strip()}" if prefix else filename.strip()
    file_doc = frappe.get_doc(
        {
            "doctype": "File",
            "file_name": final_name,
            "attached_to_doctype": "SO Line Tracker",
            "attached_to_name": tracker_name,
            "is_private": 1,
            "content": content_bytes,
        }
    )
    file_doc.insert(ignore_permissions=True)
    return {
        "name": file_doc.name,
        "file_name": file_doc.file_name,
        "file_url": file_doc.file_url,
    }


def _submit_confirmation(
    *,
    tracker_name: str,
    kind: Literal["spec", "sample"],
    remark: str,
    attachment_filename: str | None,
    attachment_content_base64: str | None,
) -> dict[str, Any]:
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if kind == "spec":
        if not can_submit_spec_confirmation(roles, user=user):
            frappe.throw(_("仅研发工程或管理员可提交符方确认"), frappe.PermissionError)
        preferred_role = "研发工程"
        prefix = "符方"
    else:
        if not can_submit_sample_confirmation(roles, user=user):
            frappe.throw(_("仅研发项目或管理员可提交样板确认"), frappe.PermissionError)
        preferred_role = "研发项目"
        prefix = "样板"

    tracker = _get_tracker_or_throw(tracker_name)
    now = now_datetime()
    actor_role = resolve_actor_role(user, preferred_role=preferred_role)

    attached_file: dict[str, Any] | None = None
    if attachment_filename and attachment_content_base64:
        attached_file = _save_native_attachment(
            tracker_name=tracker.name,
            filename=attachment_filename,
            content_base64=attachment_content_base64,
            prefix=prefix,
        )

    try:
        updates, history = apply_parallel_confirmation(
            current_stage=str(tracker.get("current_stage") or ""),
            spec_status=str(tracker.get("spec_confirm_status") or ""),
            sample_status=str(tracker.get("sample_confirm_status") or ""),
            kind=kind,
            remark=remark,
            actor=user,
            actor_role=actor_role,
            now=now,
        )
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)

    apply_tracker_transition(tracker, updates, history)
    tracker.save(ignore_permissions=True)
    return {
        "tracker": tracker.name,
        "current_stage": tracker.current_stage,
        "spec_confirm_status": tracker.spec_confirm_status,
        "sample_confirm_status": tracker.sample_confirm_status,
        "material_release_status": tracker.material_release_status,
        "blocking_reason": tracker.blocking_reason,
        "attachment": attached_file,
    }


@frappe.whitelist()
def submit_spec_confirmation(
    tracker_name: str,
    remark: str = "",
    attachment_filename: str | None = None,
    attachment_content_base64: str | None = None,
) -> dict[str, Any]:
    """Submit 符方 confirmation (with optional PDF/PNG/JPEG attachment) for an SO Line."""
    return _submit_confirmation(
        tracker_name=tracker_name,
        kind="spec",
        remark=remark,
        attachment_filename=attachment_filename,
        attachment_content_base64=attachment_content_base64,
    )


@frappe.whitelist()
def submit_sample_confirmation(
    tracker_name: str,
    remark: str = "",
    attachment_filename: str | None = None,
    attachment_content_base64: str | None = None,
) -> dict[str, Any]:
    """Submit 样板确认 (with optional PDF/PNG/JPEG attachment) for an SO Line."""
    return _submit_confirmation(
        tracker_name=tracker_name,
        kind="sample",
        remark=remark,
        attachment_filename=attachment_filename,
        attachment_content_base64=attachment_content_base64,
    )


@frappe.whitelist()
def upload_tracker_attachment(
    tracker_name: str,
    filename: str,
    content_base64: str,
    category: str = "",
) -> dict[str, Any]:
    """Attach a PDF/PNG/JPEG file natively onto an SO Line Tracker."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not has_any_role(roles, ATTACHMENT_UPLOAD_ROLES, user=user):
        frappe.throw(_("无权为该销售订单行上传工程附件"), frappe.PermissionError)

    tracker = _get_tracker_or_throw(tracker_name)
    return _save_native_attachment(
        tracker_name=tracker.name,
        filename=filename,
        content_base64=content_base64,
        prefix=category.strip(),
    )


@frappe.whitelist()
def approve_material_release(tracker_name: str, note: str = "") -> dict[str, Any]:
    """Execute 物料放行 once both 符方 and 样板确认 are approved."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_manage_material_release(roles, user=user):
        frappe.throw(_("仅工程文员或管理员可执行物料放行"), frappe.PermissionError)

    tracker = _get_tracker_or_throw(tracker_name)
    now = now_datetime()
    actor_role = resolve_actor_role(user, preferred_role="工程文员")

    try:
        updates, history = apply_material_release_approval(
            current_stage=str(tracker.get("current_stage") or ""),
            spec_status=str(tracker.get("spec_confirm_status") or ""),
            sample_status=str(tracker.get("sample_confirm_status") or ""),
            note=note,
            actor=user,
            actor_role=actor_role,
            now=now,
        )
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)

    apply_tracker_transition(tracker, updates, history)
    tracker.save(ignore_permissions=True)
    return {
        "tracker": tracker.name,
        "current_stage": tracker.current_stage,
        "material_release_status": tracker.material_release_status,
        "blocking_reason": tracker.blocking_reason,
    }


@frappe.whitelist()
def return_material_release(
    tracker_name: str,
    reason: str,
    target: str = "both",
) -> dict[str, Any]:
    """Return task from 物料放行 back to R&D and reset targeted confirmation(s)."""
    user = frappe.session.user or "Guest"
    roles = frappe.get_roles(user)
    if not can_manage_material_release(roles, user=user):
        frappe.throw(_("仅工程文员或管理员可退回物料放行"), frappe.PermissionError)

    tracker = _get_tracker_or_throw(tracker_name)
    now = now_datetime()
    actor_role = resolve_actor_role(user, preferred_role="工程文员")

    try:
        updates, history = apply_material_release_return(
            current_stage=str(tracker.get("current_stage") or ""),
            reason=reason,
            target=target,
            actor=user,
            actor_role=actor_role,
            now=now,
        )
    except ValueError as exc:
        frappe.throw(_(str(exc)), frappe.ValidationError)

    apply_tracker_transition(tracker, updates, history)
    tracker.save(ignore_permissions=True)
    return {
        "tracker": tracker.name,
        "current_stage": tracker.current_stage,
        "material_release_status": tracker.material_release_status,
        "spec_confirm_status": tracker.spec_confirm_status,
        "sample_confirm_status": tracker.sample_confirm_status,
        "blocking_reason": tracker.blocking_reason,
    }
