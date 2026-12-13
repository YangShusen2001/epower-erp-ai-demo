from __future__ import annotations

from frappe.model.document import Document


class SOLineBOMReviewLog(Document):
    """Child table row recording BOM submission, rejection, and approval snapshots."""
