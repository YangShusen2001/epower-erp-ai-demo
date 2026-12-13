from __future__ import annotations

from frappe.model.document import Document


class SOLineTrackerHistory(Document):
    """Child table row recording stage transitions and blockers for an SO Line Tracker."""
