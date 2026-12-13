from __future__ import annotations

from frappe import _


def get_data() -> list[dict[str, str]]:
    """Return desktop module metadata for Epower ERP."""
    return [
        {
            "module_name": "Epower ERP",
            "type": "module",
            "label": _("离散制造协同"),
        }
    ]
