from __future__ import annotations

import json
from datetime import date, datetime, time
from typing import Any

import pytest
from epower_erp.notifications import InMemoryRecorderChannel, WeComWebhookChannel
from epower_erp.rules.bom_review import BOM_DRAFT, BOM_PENDING_REVIEW
from epower_erp.rules.reminders import (
    ActiveReminderNode,
    ExistingTimerState,
    ReminderConfig,
    ReminderMessage,
    TrackerReminderSnapshot,
    compute_active_reminder_nodes,
    evaluate_timer_tick,
    is_within_work_hours,
    next_work_window_start,
    parse_hhmm,
    plan_timer_sync,
    render_smtp_email,
    render_wecom_payload,
    split_recipient_list,
    validate_reminder_config,
)
from epower_erp.rules.so_tracking import (
    CONFIRM_APPROVED,
    CONFIRM_PENDING,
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


def test_reminder_config_validation_and_work_hours_window() -> None:
    assert parse_hhmm("09:00") == time(9, 0)
    assert parse_hhmm("18:30") == time(18, 30)
    for bad in ("", "9:00", "25:00", "12:60", "abc"):
        with pytest.raises(ValueError):
            parse_hhmm(bad)

    cfg = validate_reminder_config(ReminderConfig())
    assert cfg.outbound_enabled is False
    assert cfg.remind_interval_minutes == 30
    assert cfg.escalation_threshold_minutes == 240
    assert cfg.work_hours_enabled is True

    with pytest.raises(ValueError, match="间隔"):
        validate_reminder_config(ReminderConfig(remind_interval_minutes=0))
    with pytest.raises(ValueError, match="升级"):
        validate_reminder_config(ReminderConfig(escalation_threshold_minutes=0))
    with pytest.raises(ValueError, match="重试"):
        validate_reminder_config(ReminderConfig(max_retries=-1))
    with pytest.raises(ValueError, match="工作时段"):
        validate_reminder_config(ReminderConfig(work_start_time="18:30", work_end_time="09:00"))

    assert is_within_work_hours(datetime(2026, 12, 13, 8, 59), cfg) is False
    assert is_within_work_hours(datetime(2026, 12, 13, 9, 0), cfg) is True
    assert is_within_work_hours(datetime(2026, 12, 13, 18, 30), cfg) is True
    assert is_within_work_hours(datetime(2026, 12, 13, 18, 31), cfg) is False

    assert next_work_window_start(datetime(2026, 12, 13, 7, 15), cfg) == datetime(
        2026, 12, 13, 9, 0
    )
    assert next_work_window_start(datetime(2026, 12, 13, 20, 45), cfg) == datetime(
        2026, 12, 14, 9, 0
    )

    demo_cfg = ReminderConfig(work_hours_enabled=False, remind_interval_minutes=1)
    assert is_within_work_hours(datetime(2026, 12, 13, 2, 30), demo_cfg) is True


def test_compute_active_reminder_nodes_and_timer_sync_planning() -> None:
    t0 = datetime(2026, 12, 13, 10, 0, 0)
    t1 = datetime(2026, 12, 13, 10, 12, 0)

    # Parallel R&D emits independent nodes for 符方 and 样板确认
    parallel_snap = TrackerReminderSnapshot(
        tracker_name="SOLT-SO-1-1",
        sales_order="SO-1",
        sales_order_item="SOI-1",
        so_item_idx=1,
        customer="华东客户",
        item_code="FG-01",
        item_name="门锁外壳",
        delivery_date=date(2026, 12, 25),
        current_stage=STAGE_PARALLEL_RD,
        blocking_reason="等待符方与样板确认完成",
        stage_entered_at=t0,
        spec_confirm_status=CONFIRM_PENDING,
        sample_confirm_status=CONFIRM_PENDING,
    )
    nodes = compute_active_reminder_nodes(parallel_snap)
    assert [(n.node_key, n.owner_role) for n in nodes] == [
        ("spec_confirm", "研发工程"),
        ("sample_confirm", "研发项目"),
    ]

    sync1 = plan_timer_sync([], nodes, now=t0, interval_minutes=30)
    assert sync1.to_close == ()
    assert len(sync1.to_create) == 2
    assert sync1.to_create[0].next_remind_at == datetime(2026, 12, 13, 10, 30, 0)

    # When 符方 passes, only 符方 timer closes while 样板确认 timer stays untouched
    existing = [
        ExistingTimerState(
            name="SORT-1",
            so_line_tracker="SOLT-SO-1-1",
            node_key=nodes[0].node_key,
            node_label=nodes[0].node_label,
            owner_role=nodes[0].owner_role,
            reset_token=nodes[0].reset_token,
            entered_at=t0,
            next_remind_at=datetime(2026, 12, 13, 10, 30, 0),
        ),
        ExistingTimerState(
            name="SORT-2",
            so_line_tracker="SOLT-SO-1-1",
            node_key=nodes[1].node_key,
            node_label=nodes[1].node_label,
            owner_role=nodes[1].owner_role,
            reset_token=nodes[1].reset_token,
            entered_at=t0,
            next_remind_at=datetime(2026, 12, 13, 10, 30, 0),
        ),
    ]
    spec_done_snap = TrackerReminderSnapshot(
        **{**parallel_snap.__dict__, "spec_confirm_status": CONFIRM_APPROVED}
    )
    nodes_after_spec = compute_active_reminder_nodes(spec_done_snap)
    assert [(n.node_key, n.owner_role) for n in nodes_after_spec] == [
        ("sample_confirm", "研发项目")
    ]
    sync2 = plan_timer_sync(existing, nodes_after_spec, now=t1, interval_minutes=30)
    assert sync2.to_close == ("SORT-1",)
    assert sync2.to_keep == ("SORT-2",)
    assert sync2.to_create == ()

    # Stage transitions: release -> BOM draft -> BOM review -> PR -> Pricing -> PO -> Done
    release_nodes = compute_active_reminder_nodes(
        TrackerReminderSnapshot(
            **{
                **parallel_snap.__dict__,
                "current_stage": STAGE_PENDING_RELEASE,
                "spec_confirm_status": CONFIRM_APPROVED,
                "sample_confirm_status": CONFIRM_APPROVED,
            }
        )
    )
    assert [(n.node_key, n.owner_role) for n in release_nodes] == [("material_release", "工程文员")]

    bom_draft_nodes = compute_active_reminder_nodes(
        TrackerReminderSnapshot(
            **{
                **parallel_snap.__dict__,
                "current_stage": STAGE_PENDING_BOM,
                "active_bom": "BOM-001",
                "bom_review_status": BOM_DRAFT,
            }
        )
    )
    assert [(n.node_key, n.owner_role) for n in bom_draft_nodes] == [("bom_draft", "结构工程师")]
    # Creating a draft BOM does not break the bom_draft reset_token
    bom_init_nodes = compute_active_reminder_nodes(
        TrackerReminderSnapshot(
            **{
                **parallel_snap.__dict__,
                "current_stage": STAGE_PENDING_BOM,
                "active_bom": "",
                "bom_review_status": "未开始",
            }
        )
    )
    assert bom_draft_nodes[0].reset_token == bom_init_nodes[0].reset_token

    # Early BOM review during R&D emits bom_review alongside R&D nodes
    early_bom_review = compute_active_reminder_nodes(
        TrackerReminderSnapshot(
            **{
                **parallel_snap.__dict__,
                "current_stage": STAGE_PARALLEL_RD,
                "active_bom": "BOM-EARLY-001",
                "bom_review_status": BOM_PENDING_REVIEW,
            }
        )
    )
    assert [(n.node_key, n.owner_role) for n in early_bom_review] == [
        ("spec_confirm", "研发工程"),
        ("sample_confirm", "研发项目"),
        ("bom_review", "研发主管"),
    ]

    bom_review_nodes = compute_active_reminder_nodes(
        TrackerReminderSnapshot(
            **{
                **parallel_snap.__dict__,
                "current_stage": STAGE_PENDING_BOM,
                "active_bom": "BOM-001",
                "bom_review_status": BOM_PENDING_REVIEW,
            }
        )
    )
    assert [(n.node_key, n.owner_role) for n in bom_review_nodes] == [("bom_review", "研发主管")]

    for stage, key, role in (
        (STAGE_PENDING_PR, "pr_generation", "计划员"),
        (STAGE_PENDING_PRICING, "pricing_entry", "开发采购"),
        (STAGE_PENDING_PO, "po_execution", "执行采购"),
    ):
        st_nodes = compute_active_reminder_nodes(
            TrackerReminderSnapshot(**{**parallel_snap.__dict__, "current_stage": stage})
        )
        assert [(n.node_key, n.owner_role) for n in st_nodes] == [(key, role)]

    for terminal in (STAGE_MATERIALS_READY, STAGE_PO_COMPLETED, STAGE_CANCELLED):
        assert (
            compute_active_reminder_nodes(
                TrackerReminderSnapshot(**{**parallel_snap.__dict__, "current_stage": terminal})
            )
            == ()
        )


def test_evaluate_timer_tick_stale_silence_and_escalation() -> None:
    entered = datetime(2026, 12, 13, 10, 0, 0)
    timer = ExistingTimerState(
        name="SORT-SO-1-1-00001",
        so_line_tracker="SOLT-SO-1-1",
        node_key="pricing_entry",
        node_label="单价录入",
        owner_role="开发采购",
        reset_token=f"{STAGE_PENDING_PRICING}:{entered.isoformat(timespec='seconds')}",
        entered_at=entered,
        next_remind_at=datetime(2026, 12, 13, 10, 30, 0),
        remind_count=0,
        is_escalated=False,
    )
    live_node = ActiveReminderNode(
        node_key="pricing_entry",
        node_label="单价录入",
        owner_role="开发采购",
        action_hint="请录入采购单价",
        reset_token=timer.reset_token,
    )
    cfg = ReminderConfig(
        outbound_enabled=True, remind_interval_minutes=30, escalation_threshold_minutes=240
    )

    # Secondary check: task already moved -> close_stale, zero send
    stale = evaluate_timer_tick(timer, [], cfg, datetime(2026, 12, 13, 10, 35, 0))
    assert stale.action == "close_stale"
    assert stale.should_send_reminder is False

    # Not due yet -> noop
    early = evaluate_timer_tick(timer, [live_node], cfg, datetime(2026, 12, 13, 10, 29, 0))
    assert early.action == "noop"

    # Due at 10:30 -> dispatch reminder only, next_remind_at += 30 min
    due = evaluate_timer_tick(timer, [live_node], cfg, datetime(2026, 12, 13, 10, 30, 0))
    assert due.action == "dispatch"
    assert due.should_send_reminder is True
    assert due.should_send_escalation is False
    assert due.next_remind_at == datetime(2026, 12, 13, 11, 0, 0)
    assert due.reminder_dedup_key == "remind:SORT-SO-1-1-00001:1"

    # Due outside work hours (19:00) -> silence_defer to next morning 09:00
    night_timer = ExistingTimerState(
        **{**timer.__dict__, "next_remind_at": datetime(2026, 12, 13, 19, 0, 0)}
    )
    silenced = evaluate_timer_tick(night_timer, [live_node], cfg, datetime(2026, 12, 13, 19, 0, 0))
    assert silenced.action == "silence_defer"
    assert silenced.next_remind_at == datetime(2026, 12, 14, 9, 0, 0)

    # Next tick overnight (even after >=240m escalation threshold) must NOT flood silence_defer
    deferred_night_timer = ExistingTimerState(
        **{
            **timer.__dict__,
            "entered_at": datetime(2026, 12, 13, 14, 0, 0),
            "next_remind_at": datetime(2026, 12, 14, 9, 0, 0),
            "is_escalated": False,
        }
    )
    overnight_noop = evaluate_timer_tick(
        deferred_night_timer, [live_node], cfg, datetime(2026, 12, 13, 19, 1, 0)
    )
    assert overnight_noop.action == "noop"

    # 240 min elapsed (14:00) -> dispatch both reminder & one-time escalation
    timer_240 = ExistingTimerState(
        **{**timer.__dict__, "next_remind_at": datetime(2026, 12, 13, 14, 0, 0), "remind_count": 7}
    )
    esc = evaluate_timer_tick(timer_240, [live_node], cfg, datetime(2026, 12, 13, 14, 0, 0))
    assert esc.action == "dispatch"
    assert esc.should_send_reminder is True
    assert esc.should_send_escalation is True
    assert esc.escalation_dedup_key == "escalate:SORT-SO-1-1-00001:1"

    # Already escalated at 270 min -> escalation does not fire twice
    timer_270 = ExistingTimerState(
        **{
            **timer.__dict__,
            "next_remind_at": datetime(2026, 12, 13, 14, 30, 0),
            "remind_count": 8,
            "is_escalated": True,
        }
    )
    after_esc = evaluate_timer_tick(timer_270, [live_node], cfg, datetime(2026, 12, 13, 14, 30, 0))
    assert after_esc.should_send_reminder is True
    assert after_esc.should_send_escalation is False


def test_templates_redaction_and_channel_adapters() -> None:
    assert split_recipient_list(" a@epower.local ; b@epower.local, a@epower.local\n") == [
        "a@epower.local",
        "b@epower.local",
    ]

    msg = ReminderMessage(
        is_escalation=True,
        sales_order="SO-2026-0008",
        so_item_idx=2,
        tracker_name="SOLT-SO-2026-0008-2",
        item_code="FG-LOCK-08",
        item_name="防盗门锁",
        delivery_date="2026-12-25",
        node_label="单价录入",
        owner_role="开发采购",
        elapsed_minutes=245,
        blocking_reason="RM-STEEL：缺少有效采购单价",
        action_hint="请录入有效采购单价与供应商",
        remind_count=8,
        dedup_key="escalate:SORT-1:1",
    )
    email = render_smtp_email(msg)
    assert "SO-2026-0008" in email.subject
    assert "超时升级" in email.subject
    assert "单价录入" in email.plain_text
    assert "<span" in email.html_body
    for forbidden in ("grand_total", "price_list_rate", "confirmed_rate"):
        assert forbidden not in email.plain_text
        assert forbidden not in email.html_body

    wecom_payload = render_wecom_payload(msg)
    assert wecom_payload["msgtype"] == "markdown"
    md_text = wecom_payload["markdown"]["content"]
    assert "SO-2026-0008" in md_text
    assert "单价录入" in md_text
    assert "2026-12-25" in md_text
    assert "请录入有效采购单价与供应商" in md_text

    # InMemoryRecorderChannel supports scripted transient failure + retry + dedup
    rec = InMemoryRecorderChannel(channel_name="SMTP", fail_attempts=1)
    res = rec.send(targets=["buyer@epower.local"], message=msg, max_retries=2)
    assert res.success is True
    assert res.retry_count == 1
    assert len(rec.sent_records) == 1

    # Duplicate dedup_key is skipped without re-sending
    dup_res = rec.send(targets=["buyer@epower.local"], message=msg, max_retries=2)
    assert dup_res.success is True
    assert dup_res.deduplicated is True
    assert len(rec.sent_records) == 1

    # WeComWebhookChannel parses errcode == 0, retries transient error, and deduplicates
    calls: list[dict[str, Any]] = []

    def fake_post(url: str, payload: dict[str, Any]) -> tuple[int, str]:
        calls.append({"url": url, "payload": payload})
        if len(calls) == 1:
            return 500, "temporary error"
        return 200, json.dumps({"errcode": 0, "errmsg": "ok"})

    wecom = WeComWebhookChannel(http_post=fake_post)
    w_res = wecom.send(
        targets=["https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo"],
        message=msg,
        max_retries=2,
    )
    assert w_res.success is True
    assert w_res.retry_count == 1
    assert len(calls) == 2

    w_dup = wecom.send(
        targets=["https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo"],
        message=msg,
        max_retries=2,
    )
    assert w_dup.deduplicated is True
    assert len(calls) == 2


def test_revision_clock_survives_upstream_progress() -> None:
    from dataclasses import replace

    from epower_erp.rules.bom_review import BOM_REJECTED

    snap = TrackerReminderSnapshot(
        "T",
        "SO",
        "L",
        1,
        "C",
        "FG",
        "FG",
        None,
        STAGE_PARALLEL_RD,
        "",
        datetime(2026, 12, 13, 10),
        active_bom="B2",
        bom_review_status=BOM_REJECTED,
    )
    nodes = {n.node_key: n for n in compute_active_reminder_nodes(snap)}
    assert set(nodes) == {"spec_confirm", "sample_confirm", "bom_draft"}
    for stage in (STAGE_PENDING_RELEASE, STAGE_PENDING_BOM):
        later = replace(snap, current_stage=stage, stage_entered_at=datetime(2026, 12, 13, 11))
        live = {n.node_key: n for n in compute_active_reminder_nodes(later)}
        assert live["bom_draft"] == nodes["bom_draft"]
        assert ("material_release" in live) == (stage == STAGE_PENDING_RELEASE)
