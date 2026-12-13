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
    }
    assert expected_services.issubset(services.keys())

    for healthy_svc in ("db", "redis-cache", "redis-queue", "backend", "frontend"):
        assert "healthcheck" in services[healthy_svc]

    assert "ERPNEXT_DEFAULT_LANG" in services["create-site"]["environment"]
    assert "zh" in str(services["create-site"]["environment"]["ERPNEXT_DEFAULT_LANG"])
    assert "epower-create-site.sh" in str(services["create-site"]["entrypoint"])

    for script_rel in ("docker/erpnext/create-site.sh", "scripts/test.sh"):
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

    # Custom Chinese roles are granted via setup/install.py after Role creation
    assert [p["role"] for p in tracker_meta["permissions"]] == ["System Manager"]

    assert history_meta["istable"] == 1
    assert bom_log_meta["istable"] == 1
    assert report_meta["ref_doctype"] == "SO Line Tracker"
    assert report_meta["report_type"] == "Script Report"
    assert workspace_meta["title"] == "离散制造协同"


def test_epower_erp_has_no_plaintext_login_code_auth() -> None:
    forbidden_markers = ("login_code", "plaintext_code", "DEMO_PASSCODE")
    for py_file in APP_ROOT.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        for marker in forbidden_markers:
            assert marker not in content, f"Forbidden plaintext login marker {marker} in {py_file}"
