from __future__ import annotations

from frappe.model.document import Document


class SOReminderLog(Document):
    """Audit log recording every reminder/escalation dispatch, silence, and retry."""
