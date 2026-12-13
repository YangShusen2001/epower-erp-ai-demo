frappe.ui.form.on("SO Line Tracker", {
	refresh(frm) {
		if (!frappe.user.has_role("System Manager")) {
			frm.disable_save();
		}
		if (frm.doc.sales_order) {
			frm.add_custom_button(__("打开销售订单"), () => {
				frappe.set_route("Form", "Sales Order", frm.doc.sales_order);
			});
		}
		frm.add_custom_button(__("返回追踪总览"), () => {
			frappe.set_route("query-report", "SO Line Tracking Overview", {
				sales_order: frm.doc.sales_order || "",
			});
		});
	},
});
