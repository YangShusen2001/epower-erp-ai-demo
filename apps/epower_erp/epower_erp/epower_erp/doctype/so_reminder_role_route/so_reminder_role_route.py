from __future__ import annotations

from frappe.model.document import Document


class SOReminderRoleRoute(Document):
    """Per-role SMTP recipient and WeCom Webhook configuration row."""
