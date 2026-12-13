frappe.ui.form.on("Sales Order", {
	refresh(frm) {
		if (frm.doc.docstatus === 1 && !frm.is_new()) {
			frm.add_custom_button(__("查看销售订单行追踪"), () => {
				frappe.set_route("List", "SO Line Tracker", {
					sales_order: frm.doc.name,
				});
			});
		}
	},
});
