from __future__ import annotations

from epower_erp.rules.setup_defaults import (
    DEFAULT_COUNTRY,
    DEFAULT_CURRENCY,
    DEFAULT_LANG,
    DEFAULT_TIMEZONE,
    normalize_setup_wizard_args,
)


def test_normalize_setup_wizard_args_fills_missing_country_currency_and_timezone() -> None:
    normalized = normalize_setup_wizard_args(
        {
            "language": "简体中文",
            "country": None,
            "currency": "",
            "timezone": "   ",
            "company_name": "树森科技演示有限公司",
        }
    )

    assert normalized["country"] == DEFAULT_COUNTRY
    assert normalized["currency"] == DEFAULT_CURRENCY
    assert normalized["timezone"] == DEFAULT_TIMEZONE
    assert normalized["company_name"] == "树森科技演示有限公司"
    assert DEFAULT_LANG == "zh"


def test_normalize_setup_wizard_args_maps_chinese_aliases_and_preserves_valid_values() -> None:
    mapped = normalize_setup_wizard_args(
        {
            "country": "中国",
            "currency": "CNY",
            "timezone": "Asia/Shanghai",
        }
    )
    assert mapped["country"] == "China"
    assert mapped["currency"] == "CNY"
    assert mapped["timezone"] == "Asia/Shanghai"

    custom = normalize_setup_wizard_args(
        {
            "country": "Singapore",
            "currency": "SGD",
            "timezone": "Asia/Singapore",
        }
    )
    assert custom["country"] == "Singapore"
    assert custom["currency"] == "SGD"
    assert custom["timezone"] == "Asia/Singapore"
