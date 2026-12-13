from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document


class SOLineTracker(Document):
    """1:1 tracking record bound to a single Sales Order Item line."""

    def validate(self) -> None:
        if not self.sales_order_item:
            frappe.throw(_("销售订单行ID不能为空"))
        if (self.qty or 0) <= 0:
            frappe.throw(_("订单数量必须大于 0"))
