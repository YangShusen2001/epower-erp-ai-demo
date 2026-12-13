from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from epower_erp.rules.bom_review import BOM_PENDING_REVIEW, BOM_REJECTED
from epower_erp.rules.so_tracking import (
    CONFIRM_APPROVED,
    STAGE_CANCELLED,
    STAGE_MATERIALS_READY,
    STAGE_PARALLEL_RD,
    STAGE_PENDING_BOM,
    STAGE_PENDING_PO,
    STAGE_PENDING_PR,
    STAGE_PENDING_PRICING,
    STAGE_PENDING_RELEASE,
    STAGE_PO_COMPLETED,
)

LOG_TYPE_REMINDER = "常规催办"
LOG_TYPE_ESCALATION = "超时升级"

STATUS_SENT = "已发送"
STATUS_ARCHIVED = "内部归档（总开关关闭）"
STATUS_SILENCED = "静音跳过"
STATUS_FAILED = "发送失败"
STATUS_NO_RECIPIENT = "跳过（无收件人）"

CHANNEL_SMTP = "SMTP"
CHANNEL_WECOM = "WeCom"
CHANNEL_INTERNAL = "Internal"

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


@dataclass(frozen=True)
class ReminderConfig:
    """Runtime settings governing reminder intervals, silence window, and outbound delivery."""

    outbound_enabled: bool = False
    remind_interval_minutes: int = 30
    escalation_threshold_minutes: int = 240
    work_hours_enabled: bool = True
    work_start_time: str = "09:00"
    work_end_time: str = "18:30"
    max_retries: int = 2
    smtp_enabled: bool = True
    wecom_enabled: bool = True


@dataclass(frozen=True)
class TrackerReminderSnapshot:
    """Minimal SO Line Tracker snapshot needed to derive active reminder nodes."""

    tracker_name: str
    sales_order: str
    sales_order_item: str
    so_item_idx: int
    customer: str
    item_code: str
    item_name: str
    delivery_date: date | str | None
    current_stage: str
    blocking_reason: str
    stage_entered_at: datetime | str | None
    spec_confirm_status: str = ""
    sample_confirm_status: str = ""
    material_release_status: str = ""
    active_bom: str = ""
    bom_review_status: str = ""
    material_request: str = ""
    pricing_status: str = ""


@dataclass(frozen=True)
class ActiveReminderNode:
    """Single active pending/blocking task node on an SO Line Tracker."""

    node_key: str
    node_label: str
    owner_role: str
    action_hint: str
    reset_token: str


@dataclass(frozen=True)
class ExistingTimerState:
    """Current persisted state of an active SO Reminder Timer."""

    name: str
    so_line_tracker: str
    node_key: str
    node_label: str
    owner_role: str
    reset_token: str
    entered_at: datetime
    next_remind_at: datetime
    remind_count: int = 0
    is_escalated: bool = False
    is_active: bool = True


@dataclass(frozen=True)
class NewTimerSpec:
    """Specification for creating a new active SO Reminder Timer."""

    node_key: str
    node_label: str
    owner_role: str
    reset_token: str
    entered_at: datetime
    next_remind_at: datetime


@dataclass(frozen=True)
class TimerSyncPlan:
    """Diff plan to close stale timers, keep matching ones, and create new timers."""

    to_close: tuple[str, ...]
    to_create: tuple[NewTimerSpec, ...]
    to_keep: tuple[str, ...]


def parse_hhmm(value: str) -> time:
    """Parse strict HH:MM 24-hour clock string into a time object."""
    cleaned = (value or "").strip()
    match = _HHMM_RE.match(cleaned)
    if not match:
        raise ValueError(f"时间格式无效（需 HH:MM）：{value}")
    return time(int(match.group(1)), int(match.group(2)))


def validate_reminder_config(config: ReminderConfig) -> ReminderConfig:
    """Validate intervals, escalation threshold, retry count, and work-hours window."""
    if int(config.remind_interval_minutes) < 1:
        raise ValueError("催办间隔分钟数必须大于等于 1")
    if int(config.escalation_threshold_minutes) < 1:
        raise ValueError("超时升级阈值分钟数必须大于等于 1")
    if int(config.max_retries) < 0:
        raise ValueError("最大重试次数不能小于 0")
    start_t = parse_hhmm(config.work_start_time)
    end_t = parse_hhmm(config.work_end_time)
    if start_t >= end_t:
        raise ValueError("工作时段开始时间必须早于结束时间")
    return config


def is_within_work_hours(now: datetime, config: ReminderConfig) -> bool:
    """Return True if work-hours silence is disabled or now falls within [start, end]."""
    if not config.work_hours_enabled:
        return True
    start_t = parse_hhmm(config.work_start_time)
    end_t = parse_hhmm(config.work_end_time)
    current_t = now.time().replace(second=0, microsecond=0)
    return start_t <= current_t <= end_t


def next_work_window_start(now: datetime, config: ReminderConfig) -> datetime:
    """Return the next datetime when the configured work-hours window opens."""
    start_t = parse_hhmm(config.work_start_time)
    today_start = datetime.combine(now.date(), start_t)
    if now.time().replace(second=0, microsecond=0) < start_t:
        return today_start
    return datetime.combine(now.date() + timedelta(days=1), start_t)


def _format_stage_token(value: datetime | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    return str(value).strip()


def compute_active_reminder_nodes(
    snapshot: TrackerReminderSnapshot,
) -> tuple[ActiveReminderNode, ...]:
    """Derive active (node_key, owner_role, reset_token) entries for an SO Line Tracker."""
    stage = snapshot.current_stage
    if stage in (STAGE_MATERIALS_READY, STAGE_PO_COMPLETED, STAGE_CANCELLED, ""):
        return ()

    stage_token = _format_stage_token(snapshot.stage_entered_at)
    revision: tuple[ActiveReminderNode, ...] = ()
    if snapshot.bom_review_status == BOM_REJECTED and snapshot.active_bom.strip():
        # The revision belongs to the cloned BOM, independent of release progress.
        revision = (
            ActiveReminderNode(
                node_key="bom_draft",
                node_label="BOM起草与修订",
                owner_role="结构工程师",
                action_hint="请修订被驳回的物料清单（BOM）并重新提交审核",
                reset_token=f"{snapshot.active_bom.strip()}:{BOM_REJECTED}",
            ),
        )
    if stage == STAGE_PENDING_BOM and revision:
        return revision
    if stage == STAGE_PARALLEL_RD:
        nodes: list[ActiveReminderNode] = []
        if snapshot.spec_confirm_status != CONFIRM_APPROVED:
            nodes.append(
                ActiveReminderNode(
                    node_key="spec_confirm",
                    node_label="符方确认",
                    owner_role="研发工程",
                    action_hint="请登录 ERPNext 在 SO 行追踪单完成符方（工程规格确认）并上传附件",
                    reset_token=f"{stage}:{stage_token}",
                )
            )
        if snapshot.sample_confirm_status != CONFIRM_APPROVED:
            nodes.append(
                ActiveReminderNode(
                    node_key="sample_confirm",
                    node_label="样板确认",
                    owner_role="研发项目",
                    action_hint="请登录 ERPNext 在 SO 行追踪单完成样板确认并上传打样附件",
                    reset_token=f"{stage}:{stage_token}",
                )
            )
        if snapshot.bom_review_status == BOM_PENDING_REVIEW and snapshot.active_bom.strip():
            nodes.append(
                ActiveReminderNode(
                    node_key="bom_review",
                    node_label="BOM审核",
                    owner_role="研发主管",
                    action_hint="请审核通过或驳回当前待审物料清单（BOM）",
                    reset_token=f"{snapshot.active_bom.strip()}:{BOM_PENDING_REVIEW}",
                )
            )
        return tuple(nodes) + revision

    if stage == STAGE_PENDING_RELEASE:
        release_nodes: list[ActiveReminderNode] = [
            ActiveReminderNode(
                node_key="material_release",
                node_label="物料放行",
                owner_role="工程文员",
                action_hint="请核对符方与样板资料后执行物料放行，或退回研发补确认",
                reset_token=f"{stage}:{stage_token}",
            ),
        ]
        if snapshot.bom_review_status == BOM_PENDING_REVIEW and snapshot.active_bom.strip():
            release_nodes.append(
                ActiveReminderNode(
                    node_key="bom_review",
                    node_label="BOM审核",
                    owner_role="研发主管",
                    action_hint="请审核通过或驳回当前待审物料清单（BOM）",
                    reset_token=f"{snapshot.active_bom.strip()}:{BOM_PENDING_REVIEW}",
                )
            )
        return tuple(release_nodes) + revision

    if stage == STAGE_PENDING_BOM:
        bom_key = snapshot.active_bom.strip() or "init"
        if snapshot.bom_review_status == BOM_PENDING_REVIEW:
            return (
                ActiveReminderNode(
                    node_key="bom_review",
                    node_label="BOM审核",
                    owner_role="研发主管",
                    action_hint="请审核通过或驳回当前待审物料清单（BOM）",
                    reset_token=f"{bom_key}:{BOM_PENDING_REVIEW}",
                ),
            )
        return (
            ActiveReminderNode(
                node_key="bom_draft",
                node_label="BOM起草与修订",
                owner_role="结构工程师",
                action_hint="请起草或修订物料清单（BOM）并提交研发主管审核",
                reset_token=f"{STAGE_PENDING_BOM}:{stage_token}",
            ),
        )

    if stage == STAGE_PENDING_PR:
        return (
            ActiveReminderNode(
                node_key="pr_generation",
                node_label="采购请购（PR）",
                owner_role="计划员",
                action_hint="请基于已审 BOM 核算净缺口并生成采购请购单（PR）",
                reset_token=f"{stage}:{stage_token}",
            ),
        )

    if stage == STAGE_PENDING_PRICING:
        return (
            ActiveReminderNode(
                node_key="pricing_entry",
                node_label="单价录入",
                owner_role="开发采购",
                action_hint="请为净缺口请购物料录入有效采购单价并指定供应商",
                reset_token=f"{stage}:{stage_token}",
            ),
        )

    if stage == STAGE_PENDING_PO:
        return (
            ActiveReminderNode(
                node_key="po_execution",
                node_label="执行采购（PO）",
                owner_role="执行采购",
                action_hint="请按供应商拆单生成并核对正式提交采购订单（PO）",
                reset_token=f"{stage}:{stage_token}",
            ),
        )

    return ()


def plan_timer_sync(
    existing_active: Sequence[ExistingTimerState],
    desired_nodes: Sequence[ActiveReminderNode],
    *,
    now: datetime,
    interval_minutes: int,
) -> TimerSyncPlan:
    """Plan which active timers to close, keep, or create on a tracker state change."""
    if int(interval_minutes) < 1:
        raise ValueError("催办间隔分钟数必须大于等于 1")

    desired_by_sig = {
        (node.node_key, node.owner_role, node.reset_token): node for node in desired_nodes
    }
    to_close: list[str] = []
    to_keep: list[str] = []
    kept_sigs: set[tuple[str, str, str]] = set()

    for timer in existing_active:
        sig = (timer.node_key, timer.owner_role, timer.reset_token)
        if sig in desired_by_sig and sig not in kept_sigs:
            kept_sigs.add(sig)
            to_keep.append(timer.name)
        else:
            to_close.append(timer.name)

    next_at = now + timedelta(minutes=int(interval_minutes))
    to_create: list[NewTimerSpec] = []
    for node in desired_nodes:
        sig = (node.node_key, node.owner_role, node.reset_token)
        if sig not in kept_sigs:
            to_create.append(
                NewTimerSpec(
                    node_key=node.node_key,
                    node_label=node.node_label,
                    owner_role=node.owner_role,
                    reset_token=node.reset_token,
                    entered_at=now,
                    next_remind_at=next_at,
                )
            )

    return TimerSyncPlan(
        to_close=tuple(to_close),
        to_create=tuple(to_create),
        to_keep=tuple(to_keep),
    )


@dataclass(frozen=True)
class TimerTickDecision:
    """Scheduler decision for a single active SO Reminder Timer at timestamp `now`."""

    action: Literal["noop", "close_stale", "silence_defer", "dispatch"]
    should_send_reminder: bool = False
    should_send_escalation: bool = False
    next_remind_at: datetime | None = None
    elapsed_minutes: int = 0
    reminder_dedup_key: str = ""
    escalation_dedup_key: str = ""
    reason: str = ""


@dataclass(frozen=True)
class ReminderMessage:
    """Single-SO-line reminder or escalation message payload (free of purchase prices)."""

    is_escalation: bool
    sales_order: str
    so_item_idx: int
    tracker_name: str
    item_code: str
    item_name: str
    delivery_date: str
    node_label: str
    owner_role: str
    elapsed_minutes: int
    blocking_reason: str
    action_hint: str
    remind_count: int
    dedup_key: str


@dataclass(frozen=True)
class RenderedEmail:
    """Rendered plain-text and semantic-highlighted HTML email content."""

    subject: str
    plain_text: str
    html_body: str


def evaluate_timer_tick(
    timer: ExistingTimerState,
    live_active_nodes: Sequence[ActiveReminderNode],
    config: ReminderConfig,
    now: datetime,
) -> TimerTickDecision:
    """Evaluate a timer with secondary live-node verification, silence window, and escalation."""
    live_sigs = {(n.node_key, n.owner_role, n.reset_token) for n in live_active_nodes}
    if (timer.node_key, timer.owner_role, timer.reset_token) not in live_sigs:
        return TimerTickDecision(
            action="close_stale",
            reason="对应待办节点已流转或办结，关闭过期计时器",
        )

    elapsed_minutes = max(0, int((now - timer.entered_at).total_seconds() // 60))
    is_remind_due = now >= timer.next_remind_at
    is_escalation_due = (not timer.is_escalated) and (
        elapsed_minutes >= int(config.escalation_threshold_minutes)
    )
    if not is_remind_due and not is_escalation_due:
        return TimerTickDecision(
            action="noop",
            elapsed_minutes=elapsed_minutes,
            reason="尚未到达下次催办或升级时间",
        )

    if not is_within_work_hours(now, config):
        defer_until = next_work_window_start(now, config)
        if timer.next_remind_at >= defer_until:
            return TimerTickDecision(
                action="noop",
                elapsed_minutes=elapsed_minutes,
                reason="已顺延至下一工作时段开始，静音期内不重复写日志",
            )
        return TimerTickDecision(
            action="silence_defer",
            next_remind_at=defer_until,
            elapsed_minutes=elapsed_minutes,
            reason="当前处于非工作静音时段，顺延至工作时段开始",
        )

    next_at = (
        now + timedelta(minutes=int(config.remind_interval_minutes))
        if is_remind_due
        else timer.next_remind_at
    )
    return TimerTickDecision(
        action="dispatch",
        should_send_reminder=is_remind_due,
        should_send_escalation=is_escalation_due,
        next_remind_at=next_at,
        elapsed_minutes=elapsed_minutes,
        reminder_dedup_key=f"remind:{timer.name}:{int(timer.remind_count) + 1}",
        escalation_dedup_key=f"escalate:{timer.name}:1",
        reason="到达催办/升级条件",
    )


def split_recipient_list(raw: str | None) -> list[str]:
    """Split comma/semicolon/newline-separated recipients and deduplicate preserving order."""
    if not raw:
        return []
    parts = re.split(r"[,;\r\n]+", str(raw))
    result: list[str] = []
    seen: set[str] = set()
    for part in parts:
        cleaned = part.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def render_smtp_email(message: ReminderMessage) -> RenderedEmail:
    """Render plain-text + semantic-highlighted HTML email without sensitive purchase prices."""
    kind_label = LOG_TYPE_ESCALATION if message.is_escalation else LOG_TYPE_REMINDER
    subject = (
        f"[{kind_label}] {message.sales_order} 第{message.so_item_idx}行"
        f" - {message.node_label}（已等待 {message.elapsed_minutes} 分钟）"
    )
    plain_text = (
        f"{kind_label}通知（单单独立催办）\n"
        f"销售订单：{message.sales_order}（第 {message.so_item_idx} 行）\n"
        f"追踪单号：{message.tracker_name}\n"
        f"成品物料：{message.item_code} {message.item_name}\n"
        f"订单交期：{message.delivery_date or '-'}\n"
        f"待办节点：{message.node_label}（责任岗位：{message.owner_role}）\n"
        f"持续等待：{message.elapsed_minutes} 分钟（第 {message.remind_count} 次催办）\n"
        f"阻塞原因：{message.blocking_reason or '-'}\n"
        f"建议动作：{message.action_hint}\n"
    )

    esc = html.escape
    badge_bg = "#D9381E" if message.is_escalation else "#1D6FA5"
    border_color = "#F39C12" if message.is_escalation else "#3498DB"
    html_body = (
        f'<div style="font-family:sans-serif;border-left:4px solid {border_color};'
        'padding:12px 16px;background:#FAFAFA;">'
        f'<div style="margin-bottom:8px;">'
        f'<span style="background:{badge_bg};color:#FFF;padding:2px 8px;'
        f'border-radius:4px;font-weight:600;font-size:12px;">{esc(kind_label)}</span> '
        f"<strong>{esc(message.sales_order)}</strong> 第 {message.so_item_idx} 行"
        "</div>"
        '<table style="border-collapse:collapse;font-size:13px;line-height:1.6;">'
        f'<tr><td style="color:#666;padding-right:12px;">追踪单号</td>'
        f"<td>{esc(message.tracker_name)}</td></tr>"
        f'<tr><td style="color:#666;padding-right:12px;">成品物料</td>'
        f"<td>{esc(message.item_code)} {esc(message.item_name)}</td></tr>"
        f'<tr><td style="color:#666;padding-right:12px;">订单交期</td>'
        f"<td>{esc(message.delivery_date or '-')}</td></tr>"
        f'<tr><td style="color:#666;padding-right:12px;">当前节点</td>'
        f"<td><strong>{esc(message.node_label)}</strong>（{esc(message.owner_role)}）</td></tr>"
        f'<tr><td style="color:#666;padding-right:12px;">持续等待</td>'
        f'<td style="color:{badge_bg};font-weight:600;">{message.elapsed_minutes} 分钟</td></tr>'
        f'<tr><td style="color:#666;padding-right:12px;">阻塞原因</td>'
        f"<td>{esc(message.blocking_reason or '-')}</td></tr>"
        f'<tr><td style="color:#666;padding-right:12px;">建议动作</td>'
        f"<td>{esc(message.action_hint)}</td></tr>"
        "</table></div>"
    )
    return RenderedEmail(subject=subject, plain_text=plain_text, html_body=html_body)


def render_wecom_payload(message: ReminderMessage) -> dict[str, Any]:
    """Render minimal WeCom group bot markdown payload (order, node, deadline, action only)."""
    kind_label = LOG_TYPE_ESCALATION if message.is_escalation else LOG_TYPE_REMINDER
    color_tag = "warning" if message.is_escalation else "info"
    content = (
        f'**【<font color="{color_tag}">{kind_label}</font>】'
        f"{message.sales_order} 第{message.so_item_idx}行**\n"
        f"> 节点：{message.node_label}（{message.owner_role}）\n"
        f"> 期限：交期 {message.delivery_date or '-'} ｜ 已等待 {message.elapsed_minutes} 分钟\n"
        f"> 动作：{message.action_hint}"
    )
    return {"msgtype": "markdown", "markdown": {"content": content}}
