from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = REPO_ROOT / "apps" / "epower_erp" / "epower_erp"


def test_docker_compose_defines_erpnext_services_healthchecks_and_zh_locale() -> None:
    compose_path = REPO_ROOT / "docker-compose.yml"
    assert compose_path.is_file()

    data: dict[str, Any] = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services: dict[str, Any] = data["services"]

    expected_services = {
        "db",
        "redis-cache",
        "redis-queue",
        "configurator",
        "create-site",
        "backend",
        "websocket",
        "queue-short",
        "queue-long",
        "scheduler",
        "frontend",
        "ai-service",
        "cockpit",
    }
    assert expected_services.issubset(services.keys())

    for healthy_svc in (
        "db",
        "redis-cache",
        "redis-queue",
        "backend",
        "frontend",
        "ai-service",
        "cockpit",
    ):
        assert "healthcheck" in services[healthy_svc]

    assert "ERPNEXT_DEFAULT_LANG" in services["create-site"]["environment"]
    assert "zh" in str(services["create-site"]["environment"]["ERPNEXT_DEFAULT_LANG"])
    assert "epower-create-site.sh" in str(services["create-site"]["entrypoint"])

    for script_rel in ("docker/erpnext/create-site.sh", "scripts/test.sh", "scripts/seed-demo.sh"):
        raw = (REPO_ROOT / script_rel).read_bytes()
        assert b"\r\n" not in raw, f"{script_rel} must use LF line endings"


def test_frappe_doctype_report_and_workspace_metadata_are_valid() -> None:
    tracker_json_path = (
        APP_ROOT / "epower_erp" / "doctype" / "so_line_tracker" / "so_line_tracker.json"
    )
    history_json_path = (
        APP_ROOT
        / "epower_erp"
        / "doctype"
        / "so_line_tracker_history"
        / "so_line_tracker_history.json"
    )
    bom_log_json_path = (
        APP_ROOT
        / "epower_erp"
        / "doctype"
        / "so_line_bom_review_log"
        / "so_line_bom_review_log.json"
    )
    report_json_path = (
        APP_ROOT
        / "epower_erp"
        / "report"
        / "so_line_tracking_overview"
        / "so_line_tracking_overview.json"
    )
    workspace_json_path = APP_ROOT / "epower_erp" / "workspace" / "epower_erp" / "epower_erp.json"

    tracker_meta: dict[str, Any] = json.loads(tracker_json_path.read_text(encoding="utf-8"))
    history_meta: dict[str, Any] = json.loads(history_json_path.read_text(encoding="utf-8"))
    bom_log_meta: dict[str, Any] = json.loads(bom_log_json_path.read_text(encoding="utf-8"))
    report_meta: dict[str, Any] = json.loads(report_json_path.read_text(encoding="utf-8"))
    workspace_meta: dict[str, Any] = json.loads(workspace_json_path.read_text(encoding="utf-8"))

    assert tracker_meta["doctype"] == "DocType"
    assert tracker_meta["name"] == "SO Line Tracker"
    assert tracker_meta["module"] == "Epower ERP"

    field_by_name = {f["fieldname"]: f for f in tracker_meta["fields"]}
    assert field_by_name["sales_order_item"]["unique"] == 1
    assert field_by_name["current_stage"]["default"] == "并行研发确认"
    assert field_by_name["spec_confirm_status"]["default"] == "待确认"
    assert field_by_name["sample_confirm_status"]["default"] == "待确认"
    assert "无需采购" in field_by_name["pricing_status"]["options"]
    assert field_by_name["history"]["options"] == "SO Line Tracker History"
    assert field_by_name["bom_review_logs"]["options"] == "SO Line BOM Review Log"
    assert field_by_name["stock_qty"]["fieldtype"] == "Float"
    assert field_by_name["stock_uom"]["options"] == "UOM"
    assert field_by_name["conversion_factor"]["fieldtype"] == "Float"

    alloc_meta: dict[str, Any] = json.loads(
        (
            APP_ROOT
            / "epower_erp"
            / "doctype"
            / "so_supply_allocation"
            / "so_supply_allocation.json"
        ).read_text(encoding="utf-8")
    )
    assert alloc_meta["doctype"] == "DocType"
    assert alloc_meta["name"] == "SO Supply Allocation"
    assert alloc_meta["module"] == "Epower ERP"
    alloc_fields = {f["fieldname"]: f for f in alloc_meta["fields"]}
    assert alloc_fields["status"]["options"] == "已占用\n已释放"
    assert alloc_fields["so_line_tracker"]["options"] == "SO Line Tracker"

    # Custom Chinese roles are granted via setup/install.py after Role creation
    assert [p["role"] for p in tracker_meta["permissions"]] == ["System Manager"]

    assert history_meta["istable"] == 1
    assert bom_log_meta["istable"] == 1
    assert report_meta["ref_doctype"] == "SO Line Tracker"
    assert report_meta["report_type"] == "Script Report"
    assert workspace_meta["name"] == "Epower ERP"
    assert workspace_meta["title"] == "Epower ERP"
    zh_csv_text = (APP_ROOT / "translations" / "zh.csv").read_text(encoding="utf-8")
    assert "Epower ERP,订单与采购工作台" in zh_csv_text

    # Ticket 04 reminder DocTypes
    reminder_doctypes: dict[str, tuple[str, dict[str, Any]]] = {
        "so_reminder_role_route": ("SO Reminder Role Route", {"istable": 1}),
        "so_reminder_settings": ("SO Reminder Settings", {"issingle": 1}),
        "so_reminder_timer": ("SO Reminder Timer", {}),
        "so_reminder_log": ("SO Reminder Log", {}),
    }
    for folder, (expected_name, checks) in reminder_doctypes.items():
        path = APP_ROOT / "epower_erp" / "doctype" / folder / f"{folder}.json"
        meta: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        assert meta["doctype"] == "DocType"
        assert meta["name"] == expected_name
        assert meta["module"] == "Epower ERP"
        for k, v in checks.items():
            assert meta[k] == v

    settings_meta: dict[str, Any] = json.loads(
        (
            APP_ROOT
            / "epower_erp"
            / "doctype"
            / "so_reminder_settings"
            / "so_reminder_settings.json"
        ).read_text(encoding="utf-8")
    )
    settings_fields = {f["fieldname"]: f for f in settings_meta["fields"]}
    assert settings_fields["outbound_enabled"]["default"] == "0"
    assert settings_fields["remind_interval_minutes"]["default"] == "30"
    assert settings_fields["escalation_threshold_minutes"]["default"] == "240"
    assert settings_fields["work_start_time"]["default"] == "09:00"
    assert settings_fields["work_end_time"]["default"] == "18:30"

    hooks_text = (APP_ROOT / "hooks.py").read_text(encoding="utf-8")
    assert '"* * * * *"' in hooks_text
    assert "epower_erp.controllers.reminders.run_scheduled_reminder_scan" in hooks_text


def test_epower_erp_has_no_plaintext_login_code_auth() -> None:
    forbidden_markers = ("login_code", "plaintext_code", "DEMO_PASSCODE")
    for py_file in APP_ROOT.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        for marker in forbidden_markers:
            assert marker not in content, f"Forbidden plaintext login marker {marker} in {py_file}"
