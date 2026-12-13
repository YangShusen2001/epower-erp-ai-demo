frappe.ui.form.on("Material Request", {
	refresh(frm) {
		const trackerName = frm.doc.epower_so_line_tracker;
		if (!trackerName) {
			return;
		}
		frm.add_custom_button(__("返回 SO 行追踪"), () => {
			frappe.set_route("Form", "SO Line Tracker", trackerName);
		});

		const isAdmin =
			frappe.user.has_role("System Manager") || frappe.session.user === "Administrator";
		if (frm.doc.docstatus === 1 && (isAdmin || frappe.user.has_role("开发采购"))) {
			frm.add_custom_button(
				__("录入采购单价与供应商"),
				() => {
					epower_erp.open_pr_pricing_dialog({
						tracker_name: trackerName,
						on_success: () => frm.reload_doc(),
					});
				},
				__("采购协同")
			);
		}
		if (frm.doc.docstatus === 1 && (isAdmin || frappe.user.has_role("执行采购"))) {
			frm.add_custom_button(
				__("按供应商拆单生成 PO"),
				() => {
					epower_erp.convert_pr_to_pos_action({
						tracker_name: trackerName,
						on_success: () => frm.reload_doc(),
					});
				},
				__("采购协同")
			);
		}
	},
});
