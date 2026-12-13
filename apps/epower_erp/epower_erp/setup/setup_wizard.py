from __future__ import annotations

import json
from typing import Any

import frappe
from frappe.desk.page.setup_wizard.setup_wizard import setup_complete as frappe_setup_complete

from epower_erp.rules.setup_defaults import (
    DEFAULT_COUNTRY,
    DEFAULT_CURRENCY,
    DEFAULT_LANG,
    DEFAULT_TIMEZONE,
    normalize_setup_wizard_args,
)


def _get_configured_defaults() -> tuple[str, str, str, str]:
    country = DEFAULT_COUNTRY
    currency = DEFAULT_CURRENCY
    timezone = DEFAULT_TIMEZONE
    lang = DEFAULT_LANG
    if frappe.db.exists("DocType", "System Settings"):
        ss = frappe.get_single("System Settings")
        country = str(ss.get("country") or "") or DEFAULT_COUNTRY
        currency = str(ss.get("currency") or "") or DEFAULT_CURRENCY
        timezone = str(ss.get("time_zone") or "") or DEFAULT_TIMEZONE
        lang = str(ss.get("language") or "") or DEFAULT_LANG
    return country, currency, timezone, lang


@frappe.whitelist()
def setup_complete_with_defaults(args: str | dict[str, Any] | None = None) -> Any:
    """Normalize empty country/currency/timezone in Setup Wizard before invoking Frappe core."""
    raw_args: dict[str, Any]
    if args is None:
        raw_args = dict(frappe.local.form_dict or {})
    elif isinstance(args, str):
        parsed = json.loads(args)
        raw_args = dict(parsed) if isinstance(parsed, dict) else {}
    else:
        raw_args = dict(args)

    default_country, default_currency, default_timezone, default_lang = _get_configured_defaults()
    normalized = normalize_setup_wizard_args(
        raw_args,
        default_country=default_country,
        default_currency=default_currency,
        default_timezone=default_timezone,
        default_lang=default_lang,
    )
    return frappe_setup_complete(json.dumps(normalized))
