from __future__ import annotations

from collections.abc import Mapping
from typing import Any

DEFAULT_COUNTRY = "China"
DEFAULT_CURRENCY = "CNY"
DEFAULT_TIMEZONE = "Asia/Shanghai"
DEFAULT_LANG = "zh"

COUNTRY_LABEL_ALIASES: dict[str, str] = {
    "中国": "China",
    "中华人民共和国": "China",
}


def _clean_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def normalize_setup_wizard_args(
    args: Mapping[str, Any],
    *,
    default_country: str = DEFAULT_COUNTRY,
    default_currency: str = DEFAULT_CURRENCY,
    default_timezone: str = DEFAULT_TIMEZONE,
    default_lang: str = DEFAULT_LANG,
) -> dict[str, Any]:
    """Ensure Setup Wizard args always carry valid Country, Currency, and Timezone."""
    normalized: dict[str, Any] = dict(args)

    raw_country = _clean_str(normalized.get("country"))
    country = COUNTRY_LABEL_ALIASES.get(raw_country, raw_country) or default_country

    currency = _clean_str(normalized.get("currency")) or default_currency
    timezone = _clean_str(normalized.get("timezone")) or default_timezone
    lang = _clean_str(normalized.get("lang")) or default_lang

    normalized["country"] = country
    normalized["currency"] = currency
    normalized["timezone"] = timezone
    normalized.setdefault("lang", lang)
    return normalized
