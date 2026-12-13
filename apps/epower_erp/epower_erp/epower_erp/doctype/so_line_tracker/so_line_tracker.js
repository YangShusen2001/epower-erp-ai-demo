function readFileAsBase64(file) {
	return new Promise((resolve, reject) => {
		const reader = new FileReader();
		reader.onload = () => resolve(String(reader.result || ""));
		reader.onerror = () => reject(new Error("读取附件失败"));
		reader.readAsDataURL(file);
	});
}

function openConfirmationDialog(frm, kind) {
	const isSpec = kind === "spec";
	const title = isSpec ? __("提交符方确认（研发工程）") : __("提交样板确认（研发项目）");
	const method = isSpec
		? "epower_erp.api.rd_workflow.submit_spec_confirmation"
		: "epower_erp.api.rd_workflow.submit_sample_confirmation";

	const d = new frappe.ui.Dialog({
		title,
		fields: [
			{
				fieldname: "remark",
				fieldtype: "Small Text",
				label: isSpec ? __("符方确认备注") : __("样板确认备注"),
				default: isSpec ? frm.doc.spec_confirm_remark || "" : frm.doc.sample_confirm_remark || "",
			},
			{
				fieldname: "attachment_html",
				fieldtype: "HTML",
				options: `<div class="form-group">
					<label class="control-label">${__("上传工程/打样附件（可选，支持 PDF/PNG/JPEG）")}</label>
					<input type="file" class="form-control epower-file-input" accept=".pdf,.png,.jpg,.jpeg" />
				</div>`,
			},
		],
		primary_action_label: __("确认通过"),
		async primary_action(values) {
			const fileInput = d.$wrapper.find(".epower-file-input")[0];
			const file = fileInput && fileInput.files && fileInput.files[0];
			let attachment_filename = null;
			let attachment_content_base64 = null;
			if (file) {
				attachment_filename = file.name;
				attachment_content_base64 = await readFileAsBase64(file);
			}
			await frappe.call({
				method,
				freeze: true,
				args: {
					tracker_name: frm.doc.name,
					remark: values.remark || "",
					attachment_filename,
					attachment_content_base64,
				},
			});
			d.hide();
			await frm.reload_doc();
		},
	});
	d.show();
}

function openBomDiffModal(bomName) {
	frappe.call({
		method: "epower_erp.api.bom_review.get_bom_version_diff",
		args: { bom_name: bomName },
		callback(r) {
			const data = r.message || {};
			const esc = frappe.utils.escape_html;
			const addedRows = (data.added || [])
				.map((x) => `<tr><td><span class="indicator-pill green">新增</span></td><td>${esc(x.item_code)}</td><td>${esc(x.item_name)}</td><td>${x.qty} ${esc(x.uom || "")}</td></tr>`)
				.join("");
			const removedRows = (data.removed || [])
				.map((x) => `<tr><td><span class="indicator-pill red">删除</span></td><td>${esc(x.item_code)}</td><td>${esc(x.item_name)}</td><td>${x.qty} ${esc(x.uom || "")}</td></tr>`)
				.join("");
			const changedRows = (data.changed || [])
				.map((x) => `<tr><td><span class="indicator-pill orange">单耗变化</span></td><td>${esc(x.item_code)}</td><td>${esc(x.item_name)}</td><td>${x.old_qty} → ${x.new_qty} (${x.delta > 0 ? "+" : ""}${x.delta}) ${esc(x.uom || "")}</td></tr>`)
				.join("");
			const html = `
				<div class="mb-3">
					<div><b>当前版本：</b>${esc(data.current_bom || "")}（V${data.revision_no || 1} / ${esc(data.review_status || "")}）</div>
					<div><b>上一版本：</b>${esc(data.previous_bom || "无（初版）")}</div>
					${data.reject_reason ? `<div class="text-danger"><b>驳回原因：</b>${esc(data.reject_reason)}</div>` : ""}
					${data.revision_note ? `<div><b>修订改动说明：</b>${esc(data.revision_note)}</div>` : ""}
					<div><b>差异摘要：</b>${esc(data.summary || "")}</div>
				</div>
				<table class="table table-bordered table-sm">
					<thead><tr><th>变更类型</th><th>物料编码</th><th>物料名称</th><th>数量变化</th></tr></thead>
					<tbody>${addedRows || removedRows || changedRows ? addedRows + removedRows + changedRows : '<tr><td colspan="4" class="text-muted text-center">与上一版本明细无差异</td></tr>'}</tbody>
				</table>
			`;
			frappe.msgprint({ title: __("BOM 版本差异对比"), message: html, wide: true });
		},
	});
}

function renderParallelStatusBoard(frm) {
	const esc = frappe.utils.escape_html;
	frm.$wrapper.find(".epower-parallel-board").remove();
	const boardHtml = `
		<div class="row epower-parallel-board" style="margin: 6px 0 10px 0;">
			<div class="col-sm-6">
				<div class="p-2 border rounded bg-light">
					<div><b>符方（研发工程规格确认）：</b>${esc(frm.doc.spec_confirm_status || "待确认")}</div>
					<div class="text-muted small">确认人：${esc(frm.doc.spec_confirmed_by || "-")}</div>
					<div class="text-muted small">备注：${esc(frm.doc.spec_confirm_remark || "暂无")}</div>
				</div>
			</div>
			<div class="col-sm-6">
				<div class="p-2 border rounded bg-light">
					<div><b>样板确认（研发项目）：</b>${esc(frm.doc.sample_confirm_status || "待确认")}</div>
					<div class="text-muted small">确认人：${esc(frm.doc.sample_confirmed_by || "-")}</div>
					<div class="text-muted small">备注：${esc(frm.doc.sample_confirm_remark || "暂无")}</div>
				</div>
			</div>
		</div>
	`;
	frm.dashboard.add_section(boardHtml, __("并行研发确认互看看板"));
	frm.dashboard.show();
}

frappe.ui.form.on("SO Line Tracker", {
	refresh(frm) {
		if (!frappe.user.has_role("System Manager")) {
			frm.disable_save();
		}

		renderParallelStatusBoard(frm);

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

		const isAdmin = frappe.user.has_role("System Manager") || frappe.session.user === "Administrator";

		if ((isAdmin || frappe.user.has_role("研发工程")) && frm.doc.current_stage !== "已取消") {
			frm.add_custom_button(__("提交符方确认"), () => openConfirmationDialog(frm, "spec"), __("研发与放行"));
		}
		if ((isAdmin || frappe.user.has_role("研发项目")) && frm.doc.current_stage !== "已取消") {
			frm.add_custom_button(__("提交样板确认"), () => openConfirmationDialog(frm, "sample"), __("研发与放行"));
		}

		if ((isAdmin || frappe.user.has_role("工程文员")) && frm.doc.current_stage !== "已取消") {
			frm.add_custom_button(
				__("执行物料放行"),
				() => {
					frappe.prompt(
						[{ fieldname: "note", fieldtype: "Small Text", label: __("放行说明") }],
						async (vals) => {
							await frappe.call({
								method: "epower_erp.api.rd_workflow.approve_material_release",
								freeze: true,
								args: { tracker_name: frm.doc.name, note: vals.note || "" },
							});
							await frm.reload_doc();
						},
						__("确认执行物料放行")
					);
				},
				__("研发与放行")
			);
			frm.add_custom_button(
				__("退回研发补确认"),
				() => {
					frappe.prompt(
						[
							{
								fieldname: "target",
								fieldtype: "Select",
								label: __("退回目标"),
								options: "both\nspec\nsample",
								default: "both",
								reqd: 1,
							},
							{
								fieldname: "reason",
								fieldtype: "Small Text",
								label: __("退回原因"),
								reqd: 1,
							},
						],
						async (vals) => {
							await frappe.call({
								method: "epower_erp.api.rd_workflow.return_material_release",
								freeze: true,
								args: {
									tracker_name: frm.doc.name,
									reason: vals.reason,
									target: vals.target,
								},
							});
							await frm.reload_doc();
						},
						__("退回研发补做确认")
					);
				},
				__("研发与放行")
			);
		}

		if (isAdmin || frappe.user.has_role("结构工程师")) {
			if (!frm.doc.active_bom) {
				frm.add_custom_button(
					__("起草物料清单（BOM）"),
					() => {
						frappe.new_doc("BOM", {
							item: frm.doc.item_code,
							epower_so_line_tracker: frm.doc.name,
							rm_cost_as_per: "Valuation Rate",
						});
					},
					__("BOM 协同")
				);
			} else {
				frm.add_custom_button(
					__("打开当前 BOM"),
					() => frappe.set_route("Form", "BOM", frm.doc.active_bom),
					__("BOM 协同")
				);
				if (frm.doc.bom_review_status === "草稿" || frm.doc.bom_review_status === "已驳回") {
					frm.add_custom_button(
						__("提交 BOM 审核"),
						() => {
							frappe.prompt(
								[{ fieldname: "revision_note", fieldtype: "Small Text", label: __("改动说明（驳回修订必填）") }],
								async (vals) => {
									await frappe.call({
										method: "epower_erp.api.bom_review.submit_bom_for_review",
										freeze: true,
										args: {
											bom_name: frm.doc.active_bom,
											revision_note: vals.revision_note || "",
										},
									});
									await frm.reload_doc();
								},
								__("提交研发主管审核")
							);
						},
						__("BOM 协同")
					);
				}
			}
		}

		if (frm.doc.active_bom) {
			frm.add_custom_button(
				__("查看 BOM 版本差异"),
				() => openBomDiffModal(frm.doc.active_bom),
				__("BOM 协同")
			);
		}

		if ((isAdmin || frappe.user.has_role("研发主管")) && frm.doc.active_bom && frm.doc.bom_review_status !== "已通过") {
			frm.add_custom_button(
				__("审核通过 BOM"),
				async () => {
					await frappe.call({
						method: "epower_erp.api.bom_review.approve_bom",
						freeze: true,
						args: { bom_name: frm.doc.active_bom },
					});
					await frm.reload_doc();
				},
				__("BOM 协同")
			);
			frm.add_custom_button(
				__("驳回 BOM"),
				() => {
					frappe.prompt(
						[{ fieldname: "reject_reason", fieldtype: "Small Text", label: __("驳回原因"), reqd: 1 }],
						async (vals) => {
							const res = await frappe.call({
								method: "epower_erp.api.bom_review.reject_bom",
								freeze: true,
								args: { bom_name: frm.doc.active_bom, reject_reason: vals.reject_reason },
							});
							const nextBom = res.message && res.message.next_draft_bom;
							if (nextBom) {
								frappe.show_alert({ message: __("已驳回并生成修订草稿 {0}", [nextBom]), indicator: "orange" });
							}
							await frm.reload_doc();
						},
						__("驳回物料清单（BOM）")
					);
				},
				__("BOM 协同")
			);
		}
	},
});
