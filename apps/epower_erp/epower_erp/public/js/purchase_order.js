frappe.ui.form.on("Purchase Order", {
	refresh(frm) {
		const trackerName = frm.doc.epower_so_line_tracker;
		if (trackerName) {
			frm.add_custom_button(__("返回 SO 行追踪"), () => {
				frappe.set_route("Form", "SO Line Tracker", trackerName);
			});
		}

		if (trackerName || (frm.doc.items || []).some((row) => row.material_request)) {
			frm.dashboard.set_headline_alert(
				__(
					"阶段一协同提示：正式提交采购订单（PO）仅在 ERPNext 内部留痕生效，系统不会向真实供应商发送外部邮件。"
				),
				"blue"
			);
		}

		const isAdmin =
			frappe.user.has_role("System Manager") || frappe.session.user === "Administrator";
		if (
			!frm.is_new() &&
			frm.doc.docstatus === 0 &&
			(isAdmin || frappe.user.has_role("执行采购"))
		) {
			frm.add_custom_button(
				__("核对并正式提交 PO"),
				() => {
					frappe.confirm(
						__("确认单价与供应商核对无误并在 ERPNext 内正式提交采购订单 {0}？", [
							frm.doc.name,
						]),
						async () => {
							await frappe.call({
								method: "epower_erp.api.procurement.submit_purchase_order",
								freeze: true,
								args: { po_name: frm.doc.name },
							});
							await frm.reload_doc();
						}
					);
				},
				__("采购协同")
			);
		}
	},
});
