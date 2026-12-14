from frappe.model.document import Document


class AIConfirmationReceipt(Document):
    """One transactionally committed result per generated AI draft."""
