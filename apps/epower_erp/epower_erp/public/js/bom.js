function ensureBomReviewPanel(frm) {
	frm.$wrapper.find(".epower-bom-review-panel").remove();
	const $tabPane =
		frm.fields_dict && frm.fields_dict.item && frm.fields_dict.item.$wrapper
			? frm.fields_dict.item.$wrapper.closest(".tab-pane")
			: $();
	const $host = $tabPane.length ? $tabPane : frm.$wrapper.find(".form-page").first();
	const $panel = $(
		`<div class="epower-bom-review-panel" style="margin: 0 0 14px 0;">
			<div class="epower-bom-prereq-slot"></div>
			<div class="epower-bom-diff-slot"></div>
		</div>`
	);
	$host.prepend($panel);
	return $panel;
}

function renderBomTrackerBannerAndDiff(frm) {
	if (!frm.doc.epower_so_line_tracker || frm.is_new()) {
		frm.$wrapper.find(".epower-bom-review-panel").remove();
		return;
	}
	const esc = frappe.utils.escape_html;
	const $panel = ensureBomReviewPanel(frm);

	frappe.call({
		method: "epower_erp.api.tracker.get_so_line_tracker_detail",
		args: { tracker_name: frm.doc.epower_so_line_tracker },
		callback(r) {
			const t = r.message || {};
			const parallel = t.parallel_confirmations || {};
			const release = t.material_release || {};
			const specStatus = (parallel.spec && parallel.spec.status) || "待确认";
			const sampleStatus = (parallel.sample && parallel.sample.status) || "待确认";
			const releaseStatus = release.status || "未开始";

			$panel.find(".epower-bom-prereq-slot").html(
				`<div class="frappe-card p-3 mb-2 border">
					<div class="font-weight-bold mb-1">${__("关联 SO 行前置条件状态")}</div>
					<div class="small">
						<b>SO 行追踪：</b>${esc(t.name || "")}（阶段：${esc(t.current_stage || "")}） |
						<b>符方：</b>${esc(specStatus)} |
						<b>样板确认：</b>${esc(sampleStatus)} |
						<b>物料放行：</b>${esc(releaseStatus)}
						${frm.doc.epower_reject_reason ? `<div class="text-danger mt-1"><b>上版驳回原因：</b>${esc(frm.doc.epower_reject_reason)}</div>` : ""}
					</div>
				</div>`
			);
		},
	});

	if (frm.doc.epower_previous_bom) {
		frappe.call({
			method: "epower_erp.api.bom_review.get_bom_version_diff",
			args: { bom_name: frm.doc.name },
			callback(r) {
				const data = r.message || {};
				const addedRows = (data.added || [])
					.map((x) => `<tr><td><span class="indicator-pill green">新增</span></td><td>${esc(x.item_code)}</td><td>${esc(x.item_name)}</td><td>${x.qty} ${esc(x.uom || "")}</td></tr>`)
					.join("");
				const removedRows = (data.removed || [])
					.map((x) => `<tr><td><span class="indicator-pill red">删除</span></td><td>${esc(x.item_code)}</td><td>${esc(x.item_name)}</td><td>${x.qty} ${esc(x.uom || "")}</td></tr>`)
					.join("");
				const changedRows = (data.changed || [])
					.map((x) => `<tr><td><span class="indicator-pill orange">单耗变化</span></td><td>${esc(x.item_code)}</td><td>${esc(x.item_name)}</td><td>${x.old_qty} → ${x.new_qty} (${x.delta > 0 ? "+" : ""}${x.delta}) ${esc(x.uom || "")}</td></tr>`)
					.join("");

				$panel.find(".epower-bom-diff-slot").html(
					`<div class="frappe-card p-3 border">
						<div class="font-weight-bold mb-1">${__("BOM 新旧版本差异对比")}</div>
						<div class="small mb-2">
							<b>对比上一版本：</b>${esc(data.previous_bom || "")} |
							<b>差异摘要：</b>${esc(data.summary || "")}
							${data.revision_note ? ` | <b>改动说明：</b>${esc(data.revision_note)}` : ""}
						</div>
						<table class="table table-bordered table-sm mb-0">
							<thead><tr><th>变更类型</th><th>物料编码</th><th>物料名称</th><th>数量变化</th></tr></thead>
							<tbody>${addedRows || removedRows || changedRows ? addedRows + removedRows + changedRows : '<tr><td colspan="4" class="text-muted text-center">与上一版本明细无差异</td></tr>'}</tbody>
						</table>
					</div>`
				);
			},
		});
	}
}

frappe.ui.form.on("BOM", {
	refresh(frm) {
		if (!frm.doc.epower_so_line_tracker) {
			frm.$wrapper.find(".epower-bom-review-panel").remove();
			return;
		}
		renderBomTrackerBannerAndDiff(frm);

		frm.add_custom_button(__("返回 SO 行追踪"), () => {
			frappe.set_route("Form", "SO Line Tracker", frm.doc.epower_so_line_tracker);
		});

		const isAdmin = frappe.user.has_role("System Manager") || frappe.session.user === "Administrator";

		if (frm.doc.docstatus === 0 && (isAdmin || frappe.user.has_role("结构工程师")) && frm.doc.epower_bom_review_status !== "已驳回") {
			frm.add_custom_button(__("提交 BOM 审核"), () => {
				const rev = cint(frm.doc.epower_revision_no || 1);
				frappe.prompt(
					[
						{
							fieldname: "revision_note",
							fieldtype: "Small Text",
							label: __("修订改动说明"),
							default: frm.doc.epower_revision_note || "",
							reqd: rev > 1 ? 1 : 0,
						},
					],
					async (vals) => {
						if (frm.is_dirty()) {
							await frm.save();
						}
						await frappe.call({
							method: "epower_erp.api.bom_review.submit_bom_for_review",
							freeze: true,
							args: {
								bom_name: frm.doc.name,
								revision_note: vals.revision_note || "",
							},
						});
						await frm.reload_doc();
					},
					__("提交研发主管审核")
				);
			});
		}

		if (frm.doc.docstatus === 0 && (isAdmin || frappe.user.has_role("研发主管")) && frm.doc.epower_bom_review_status !== "已驳回") {
			frm.add_custom_button(__("审核通过 BOM"), async () => {
				await frappe.call({
					method: "epower_erp.api.bom_review.approve_bom",
					freeze: true,
					args: { bom_name: frm.doc.name },
				});
				await frm.reload_doc();
			});
			frm.add_custom_button(__("驳回 BOM"), () => {
				frappe.prompt(
					[{ fieldname: "reject_reason", fieldtype: "Small Text", label: __("驳回原因"), reqd: 1 }],
					async (vals) => {
						const res = await frappe.call({
							method: "epower_erp.api.bom_review.reject_bom",
							freeze: true,
							args: { bom_name: frm.doc.name, reject_reason: vals.reject_reason },
						});
						const nextBom = res.message && res.message.next_draft_bom;
						if (nextBom) {
							frappe.set_route("Form", "BOM", nextBom);
						} else {
							await frm.reload_doc();
						}
					},
					__("驳回物料清单（BOM）")
				);
			});
		}
	},
});
