from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import frappe
from frappe.utils import get_datetime, now_datetime

from epower_erp.epower_erp.doctype.so_reminder_settings.so_reminder_settings import (
    settings_doc_to_config,
)
from epower_erp.notifications.base import DeliveryResult, NotificationChannel
from epower_erp.notifications.smtp import SMTPNotificationChannel
from epower_erp.notifications.wecom import WeComWebhookChannel
from epower_erp.rules.bom_review import BOM_ACTION_SUBMIT
from epower_erp.rules.reminders import (
    CHANNEL_INTERNAL,
    CHANNEL_SMTP,
    CHANNEL_WECOM,
    LOG_TYPE_ESCALATION,
    LOG_TYPE_REMINDER,
    STATUS_ARCHIVED,
    STATUS_FAILED,
    STATUS_NO_RECIPIENT,
    STATUS_SENT,
    STATUS_SILENCED,
    ActiveReminderNode,
    ExistingTimerState,
    ReminderConfig,
    ReminderMessage,
    TrackerReminderSnapshot,
    compute_active_reminder_nodes,
    evaluate_timer_tick,
    plan_timer_sync,
    split_recipient_list,
)

TIMER_SELECT_FIELDS: tuple[str, ...] = (
    "name",
    "so_line_tracker",
    "node_key",
    "node_label",
    "owner_role",
    "reset_token",
    "entered_at",
    "next_remind_at",
    "remind_count",
    "is_escalated",
    "is_active",
)


@dataclass(frozen=True)
class RoleRouteConfig:
    """Normalized notification targets for a single business role."""

    enabled: bool
    smtp_emails: tuple[str, ...]
    wecom_webhook: str


@dataclass(frozen=True)
class EscalationTargets:
    """Supervisor/Admin targets for 240-minute escalation alerts."""

    emails: tuple[str, ...]
    wecom_webhook: str


@dataclass(frozen=True)
class LoadedReminderSettings:
    """Loaded runtime reminder configuration, role routes, and escalation targets."""

    config: ReminderConfig
    routes_by_role: dict[str, RoleRouteConfig]
    escalation_targets: EscalationTargets


def _load_reminder_settings() -> LoadedReminderSettings:
    if not frappe.db.exists("DocType", "SO Reminder Settings"):
        return LoadedReminderSettings(
            config=ReminderConfig(),
            routes_by_role={},
            escalation_targets=EscalationTargets(emails=(), wecom_webhook=""),
        )

    settings = frappe.get_single("SO Reminder Settings")
    config = settings_doc_to_config(settings)
    routes_by_role: dict[str, RoleRouteConfig] = {}
    for row in settings.get("role_routes") or []:
        role_name = str(row.get("role") or "").strip()
        if not role_name:
            continue
        routes_by_role[role_name] = RoleRouteConfig(
            enabled=bool(row.get("enabled")),
            smtp_emails=tuple(split_recipient_list(row.get("smtp_emails"))),
            wecom_webhook=str(row.get("wecom_webhook") or "").strip(),
        )

    escalation_targets = EscalationTargets(
        emails=tuple(split_recipient_list(settings.get("escalation_emails"))),
        wecom_webhook=str(settings.get("escalation_wecom_webhook") or "").strip(),
    )
    return LoadedReminderSettings(
        config=config,
        routes_by_role=routes_by_role,
        escalation_targets=escalation_targets,
    )


def _tracker_to_snapshot(tracker: Any) -> TrackerReminderSnapshot:
    return TrackerReminderSnapshot(
        tracker_name=str(tracker.get("name") or ""),
        sales_order=str(tracker.get("sales_order") or ""),
        sales_order_item=str(tracker.get("sales_order_item") or ""),
        so_item_idx=int(tracker.get("so_item_idx") or 0),
        customer=str(tracker.get("customer") or ""),
        item_code=str(tracker.get("item_code") or ""),
        item_name=str(tracker.get("item_name") or tracker.get("item_code") or ""),
        delivery_date=tracker.get("delivery_date"),
        current_stage=str(tracker.get("current_stage") or ""),
        blocking_reason=str(tracker.get("blocking_reason") or ""),
        stage_entered_at=tracker.get("stage_entered_at"),
        spec_confirm_status=str(tracker.get("spec_confirm_status") or ""),
        sample_confirm_status=str(tracker.get("sample_confirm_status") or ""),
        material_release_status=str(tracker.get("material_release_status") or ""),
        active_bom=str(tracker.get("active_bom") or ""),
        bom_review_status=str(tracker.get("bom_review_status") or ""),
        material_request=str(tracker.get("material_request") or ""),
        pricing_status=str(tracker.get("pricing_status") or ""),
    )


def _row_to_timer_state(row: Any) -> ExistingTimerState:
    return ExistingTimerState(
        name=str(row.get("name") or ""),
        so_line_tracker=str(row.get("so_line_tracker") or ""),
        node_key=str(row.get("node_key") or ""),
        node_label=str(row.get("node_label") or ""),
        owner_role=str(row.get("owner_role") or ""),
        reset_token=str(row.get("reset_token") or ""),
        entered_at=get_datetime(row.get("entered_at")),
        next_remind_at=get_datetime(row.get("next_remind_at")),
        remind_count=int(row.get("remind_count") or 0),
        is_escalated=bool(row.get("is_escalated")),
        is_active=bool(row.get("is_active")),
    )


def _close_timers(timer_names: tuple[str, ...], *, now: datetime, reason: str) -> None:
    for timer_name in timer_names:
        frappe.db.set_value(
            "SO Reminder Timer",
            timer_name,
            {
                "is_active": 0,
                "closed_at": now,
                "close_reason": reason,
            },
        )


def sync_timers_for_tracker(
    tracker: Any,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Close obsolete timers and create fresh per-node timers in the active transaction."""
    if not frappe.db.exists("DocType", "SO Reminder Timer"):
        return {"closed": [], "created": [], "kept": []}

    current_now = get_datetime(now) if now else now_datetime()
    loaded = _load_reminder_settings()

    active_rows = frappe.db.sql(
        f"""SELECT {", ".join(TIMER_SELECT_FIELDS)} FROM `tabSO Reminder Timer`
            WHERE so_line_tracker=%s AND is_active=1 ORDER BY creation FOR UPDATE""",
        (tracker.name,),
        as_dict=True,
    )
    existing_states = [_row_to_timer_state(row) for row in active_rows]
    desired_nodes = compute_active_reminder_nodes(_tracker_to_snapshot(tracker))
    plan = plan_timer_sync(
        existing_states,
        desired_nodes,
        now=current_now,
        interval_minutes=loaded.config.remind_interval_minutes,
    )

    _close_timers(plan.to_close, now=current_now, reason="节点流转、退回或已办结重置")

    created_names: list[str] = []
    for spec in plan.to_create:
        entered = spec.entered_at
        if now and spec.node_key == "bom_review":
            submitted = [
                get_datetime(log.action_time)
                for log in tracker.bom_review_logs
                if log.bom_name == tracker.active_bom
                and log.action == BOM_ACTION_SUBMIT
                and log.action_time
            ]
            if not submitted:
                submitted = [
                    get_datetime(h.event_time)
                    for h in tracker.history
                    if h.event_type == "提交BOM审核"
                    and (h.note or "").startswith(f"提交 {tracker.active_bom}（")
                    and h.event_time
                ]
            if submitted:
                entered = max(submitted)
        if now and spec.node_key == "bom_draft" and tracker.active_bom:
            # A rejected BOM may predate or follow the current release stage.
            rejected = [h.event_time for h in tracker.history if h.event_type == "BOM审核驳回"]
            if rejected:
                entered = get_datetime(rejected[-1])
        timer_doc = frappe.get_doc(
            {
                "doctype": "SO Reminder Timer",
                "so_line_tracker": tracker.name,
                "sales_order": tracker.sales_order,
                "sales_order_item": tracker.sales_order_item,
                "so_item_idx": int(tracker.so_item_idx or 0),
                "item_code": tracker.item_code,
                "node_key": spec.node_key,
                "node_label": spec.node_label,
                "owner_role": spec.owner_role,
                "reset_token": spec.reset_token,
                "entered_at": entered,
                "next_remind_at": entered + (spec.next_remind_at - spec.entered_at),
                "remind_count": 0,
                "is_escalated": 0,
                "is_active": 1,
            }
        )
        timer_doc.insert(ignore_permissions=True)
        created_names.append(str(timer_doc.name))

    return {
        "closed": list(plan.to_close),
        "created": created_names,
        "kept": list(plan.to_keep),
    }


def backfill_active_timers() -> int:
    """Reconcile existing trackers without changing a matching timer's clock."""
    if not frappe.db.exists("DocType", "SO Reminder Timer"):
        return 0
    created = 0
    for name in frappe.get_all("SO Line Tracker", pluck="name", order_by="name"):
        tracker = frappe.get_doc("SO Line Tracker", name, for_update=True)
        start = tracker.get("stage_entered_at") or tracker.creation
        result = sync_timers_for_tracker(tracker, now=get_datetime(start))
        created += len(result["created"])
    return created


def on_tracker_after_insert(doc: Any, method: str | None = None) -> None:
    """Create initial SO Reminder Timer(s) immediately when an SO Line Tracker is created."""
    sync_timers_for_tracker(doc)


def on_tracker_on_update(doc: Any, method: str | None = None) -> None:
    """Sync active SO Reminder Timer(s) whenever an SO Line Tracker transitions or resets."""
    sync_timers_for_tracker(doc)


def _resolve_role_users_emails(role_name: str, *, include_admin: bool = False) -> list[str]:
    user_ids = frappe.get_all(
        "Has Role",
        filters={"role": role_name, "parenttype": "User"},
        pluck="parent",
    )
    if not user_ids:
        return []
    users = frappe.get_all(
        "User",
        filters={"name": ["in", list(dict.fromkeys(user_ids))], "enabled": 1},
        fields=["name", "email"],
    )
    emails: list[str] = []
    for usr in users:
        uid = str(usr.get("name") or "")
        if uid in ("Guest", "") or (not include_admin and uid == "Administrator"):
            continue
        if not include_admin and "System Manager" in frappe.get_roles(uid):
            continue
        addr = str(usr.get("email") or uid).strip()
        if "@" in addr and addr not in emails:
            emails.append(addr)
    return emails


def _resolve_targets_for_message(
    *,
    owner_role: str,
    is_escalation: bool,
    loaded: LoadedReminderSettings,
) -> tuple[bool, list[str], str]:
    if is_escalation:
        emails = list(loaded.escalation_targets.emails)
        if not emails:
            emails = _resolve_role_users_emails("System Manager", include_admin=True)
        return True, emails, loaded.escalation_targets.wecom_webhook

    route = loaded.routes_by_role.get(owner_role)
    if route is not None and not route.enabled:
        return False, [], ""

    emails = list(route.smtp_emails) if route else []
    if not emails:
        emails = _resolve_role_users_emails(owner_role, include_admin=False)
    webhook = route.wecom_webhook if route else ""
    return True, emails, webhook


def _create_reminder_log(
    *,
    timer: ExistingTimerState,
    sales_order: str,
    log_type: str,
    channel: str,
    target: str,
    delivery_status: str,
    sent_at: datetime,
    retry_count: int = 0,
    dedup_key: str = "",
    summary: str = "",
    error_message: str = "",
) -> str:
    log_doc = frappe.get_doc(
        {
            "doctype": "SO Reminder Log",
            "timer": timer.name,
            "so_line_tracker": timer.so_line_tracker,
            "sales_order": sales_order,
            "node_label": timer.node_label,
            "owner_role": timer.owner_role,
            "log_type": log_type,
            "channel": channel,
            "target": target,
            "delivery_status": delivery_status,
            "sent_at": sent_at,
            "retry_count": retry_count,
            "dedup_key": dedup_key,
            "summary": summary,
            "error_message": error_message,
        }
    )
    log_doc.insert(ignore_permissions=True)
    return str(log_doc.name)


def _already_logged_dedup(dedup_key: str, channel: str) -> bool:
    if not dedup_key:
        return False
    return bool(
        frappe.db.exists(
            "SO Reminder Log",
            {
                "dedup_key": dedup_key,
                "channel": channel,
                "delivery_status": STATUS_ARCHIVED if channel == CHANNEL_INTERNAL else STATUS_SENT,
            },
        )
    )


def _build_reminder_message(
    *,
    snapshot: TrackerReminderSnapshot,
    node: ActiveReminderNode,
    is_escalation: bool,
    elapsed_minutes: int,
    remind_count: int,
    dedup_key: str,
) -> ReminderMessage:
    return ReminderMessage(
        is_escalation=is_escalation,
        sales_order=snapshot.sales_order,
        so_item_idx=snapshot.so_item_idx,
        tracker_name=snapshot.tracker_name,
        item_code=snapshot.item_code,
        item_name=snapshot.item_name,
        delivery_date=str(snapshot.delivery_date or ""),
        node_label=node.node_label,
        owner_role=node.owner_role,
        elapsed_minutes=elapsed_minutes,
        blocking_reason=snapshot.blocking_reason,
        action_hint=node.action_hint,
        remind_count=remind_count,
        dedup_key=dedup_key,
    )


def _dispatch_message_for_timer(
    *,
    timer: ExistingTimerState,
    message: ReminderMessage,
    loaded: LoadedReminderSettings,
    active_channels: Mapping[str, NotificationChannel],
    now: datetime,
) -> list[str]:
    config = loaded.config
    log_type = LOG_TYPE_ESCALATION if message.is_escalation else LOG_TYPE_REMINDER
    created_logs: list[str] = []

    if not config.outbound_enabled:
        if not _already_logged_dedup(message.dedup_key, CHANNEL_INTERNAL):
            created_logs.append(
                _create_reminder_log(
                    timer=timer,
                    sales_order=message.sales_order,
                    log_type=log_type,
                    channel=CHANNEL_INTERNAL,
                    target="内部归档",
                    delivery_status=STATUS_ARCHIVED,
                    sent_at=now,
                    dedup_key=message.dedup_key,
                    summary=(
                        f"{message.sales_order} 第{message.so_item_idx}行"
                        f" [{timer.node_label}] {log_type}（外发总开关关闭，已内部归档）"
                    ),
                )
            )
        return created_logs

    route_enabled, smtp_emails, wecom_webhook = _resolve_targets_for_message(
        owner_role=timer.owner_role,
        is_escalation=message.is_escalation,
        loaded=loaded,
    )
    if not route_enabled:
        created_logs.append(
            _create_reminder_log(
                timer=timer,
                sales_order=message.sales_order,
                log_type=log_type,
                channel=CHANNEL_INTERNAL,
                target=timer.owner_role,
                delivery_status=STATUS_NO_RECIPIENT,
                sent_at=now,
                dedup_key=message.dedup_key,
                summary=f"岗位 {timer.owner_role} 已禁用外发通知",
            )
        )
        return created_logs

    channel_specs: tuple[tuple[str, bool, Sequence[str]], ...] = (
        (CHANNEL_SMTP, config.smtp_enabled, smtp_emails),
        (CHANNEL_WECOM, config.wecom_enabled, [wecom_webhook] if wecom_webhook else ()),
    )

    dispatched_any_channel = False
    for channel_name, channel_enabled, targets in channel_specs:
        if not (channel_enabled and targets and channel_name in active_channels):
            continue
        dispatched_any_channel = True
        if _already_logged_dedup(message.dedup_key, channel_name):
            continue
        res: DeliveryResult = active_channels[channel_name].send(
            targets=targets,
            message=message,
            max_retries=config.max_retries,
        )
        if not res.deduplicated:
            created_logs.append(
                _create_reminder_log(
                    timer=timer,
                    sales_order=message.sales_order,
                    log_type=log_type,
                    channel=channel_name,
                    target=res.target,
                    delivery_status=STATUS_SENT if res.success else STATUS_FAILED,
                    sent_at=now,
                    retry_count=res.retry_count,
                    dedup_key=message.dedup_key,
                    summary=res.summary,
                    error_message=res.error_message,
                )
            )

    if not dispatched_any_channel:
        created_logs.append(
            _create_reminder_log(
                timer=timer,
                sales_order=message.sales_order,
                log_type=log_type,
                channel=CHANNEL_INTERNAL,
                target=timer.owner_role,
                delivery_status=STATUS_NO_RECIPIENT,
                sent_at=now,
                dedup_key=message.dedup_key,
                summary=(
                    f"{message.sales_order} [{timer.node_label}] 未配置可用收件邮箱或企微 Webhook"
                ),
            )
        )

    return created_logs


def scan_and_dispatch_due_reminders(
    *,
    now: datetime | None = None,
    channels: Mapping[str, NotificationChannel] | None = None,
) -> dict[str, Any]:
    """Minute-level scheduler scan dispatching per-SO-line independent reminders & escalations."""
    if not frappe.db.exists("DocType", "SO Reminder Timer"):
        return {
            "scanned": 0,
            "closed_stale": 0,
            "silenced": 0,
            "reminded": 0,
            "escalation_attempted": 0,
            "escalated": 0,
            "logs": [],
        }

    current_now = get_datetime(now) if now else now_datetime()
    loaded = _load_reminder_settings()
    active_channels: Mapping[str, NotificationChannel] = (
        channels
        if channels is not None
        else {
            CHANNEL_SMTP: SMTPNotificationChannel(),
            CHANNEL_WECOM: WeComWebhookChannel(),
        }
    )

    # Both HTTP and scheduler transactions own their rows until commit.
    # SKIP LOCKED prevents another worker dispatching the same due interval.
    timer_rows = frappe.db.sql(
        f"""SELECT {", ".join(TIMER_SELECT_FIELDS)} FROM `tabSO Reminder Timer`
            WHERE is_active=1 ORDER BY entered_at, name FOR UPDATE SKIP LOCKED""",
        as_dict=True,
    )

    summary_counts = {
        "scanned": len(timer_rows),
        "closed_stale": 0,
        "silenced": 0,
        "reminded": 0,
        "escalation_attempted": 0,
        "escalated": 0,
    }
    created_logs: list[str] = []

    for row in timer_rows:
        timer = _row_to_timer_state(row)
        if not frappe.db.exists("SO Line Tracker", timer.so_line_tracker):
            _close_timers((timer.name,), now=current_now, reason="关联 SO Line Tracker 不存在")
            summary_counts["closed_stale"] += 1
            continue

        tracker_doc = frappe.get_doc("SO Line Tracker", timer.so_line_tracker)
        snapshot = _tracker_to_snapshot(tracker_doc)
        live_nodes = compute_active_reminder_nodes(snapshot)
        decision = evaluate_timer_tick(timer, live_nodes, loaded.config, current_now)

        if decision.action == "close_stale":
            _close_timers((timer.name,), now=current_now, reason=decision.reason)
            summary_counts["closed_stale"] += 1
            continue

        if decision.action == "noop":
            continue

        if decision.action == "silence_defer":
            if decision.next_remind_at is not None:
                frappe.db.set_value(
                    "SO Reminder Timer",
                    timer.name,
                    "next_remind_at",
                    decision.next_remind_at,
                )
            created_logs.append(
                _create_reminder_log(
                    timer=timer,
                    sales_order=snapshot.sales_order,
                    log_type=LOG_TYPE_REMINDER,
                    channel=CHANNEL_INTERNAL,
                    target=timer.owner_role,
                    delivery_status=STATUS_SILENCED,
                    sent_at=current_now,
                    summary=(
                        f"{snapshot.sales_order} 第{snapshot.so_item_idx}行 [{timer.node_label}] "
                        f"静音顺延至 {decision.next_remind_at}"
                    ),
                )
            )
            summary_counts["silenced"] += 1
            continue

        node = next(
            (
                n
                for n in live_nodes
                if (n.node_key, n.owner_role, n.reset_token)
                == (timer.node_key, timer.owner_role, timer.reset_token)
            ),
            ActiveReminderNode(
                node_key=timer.node_key,
                node_label=timer.node_label,
                owner_role=timer.owner_role,
                action_hint="请登录 ERPNext 处理该待办节点",
                reset_token=timer.reset_token,
            ),
        )

        timer_updates: dict[str, Any] = {}
        if decision.should_send_reminder:
            next_count = int(timer.remind_count) + 1
            remind_msg = _build_reminder_message(
                snapshot=snapshot,
                node=node,
                is_escalation=False,
                elapsed_minutes=decision.elapsed_minutes,
                remind_count=next_count,
                dedup_key=decision.reminder_dedup_key,
            )
            created_logs.extend(
                _dispatch_message_for_timer(
                    timer=timer,
                    message=remind_msg,
                    loaded=loaded,
                    active_channels=active_channels,
                    now=current_now,
                )
            )
            timer_updates.update(
                {
                    "remind_count": next_count,
                    "last_reminded_at": current_now,
                    "next_remind_at": decision.next_remind_at,
                }
            )
            summary_counts["reminded"] += 1

        if decision.should_send_escalation:
            esc_msg = _build_reminder_message(
                snapshot=snapshot,
                node=node,
                is_escalation=True,
                elapsed_minutes=decision.elapsed_minutes,
                remind_count=int(timer_updates.get("remind_count", timer.remind_count)),
                dedup_key=decision.escalation_dedup_key,
            )
            created_logs.extend(
                _dispatch_message_for_timer(
                    timer=timer,
                    message=esc_msg,
                    loaded=loaded,
                    active_channels=active_channels,
                    now=current_now,
                )
            )
            # An archive or a failed attempt is not a delivered escalation.
            if frappe.db.exists(
                "SO Reminder Log",
                {
                    "dedup_key": esc_msg.dedup_key,
                    "channel": ["in", [CHANNEL_SMTP, CHANNEL_WECOM]],
                    "delivery_status": ["in", [STATUS_SENT, STATUS_FAILED]],
                    "sent_at": current_now,
                },
            ):
                summary_counts["escalation_attempted"] += 1
            if any(
                _already_logged_dedup(esc_msg.dedup_key, channel)
                for channel in (CHANNEL_SMTP, CHANNEL_WECOM)
            ):
                timer_updates.update({"is_escalated": 1, "escalated_at": current_now})
                summary_counts["escalated"] += 1

        if timer_updates:
            frappe.db.set_value("SO Reminder Timer", timer.name, timer_updates)

    return {**summary_counts, "logs": created_logs}


def run_scheduled_reminder_scan() -> dict[str, Any]:
    """Frappe Scheduler cron entry point executed every minute."""
    return scan_and_dispatch_due_reminders()
