from __future__ import annotations

from frappe.model.document import Document


class SOReminderTimer(Document):
    """Per-SO-line × active-node independent reminder timer record."""
