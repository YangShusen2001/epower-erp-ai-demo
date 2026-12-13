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

function applyBomFormActionButtons(frm, trackerDetail) {
	const bomLabels = [__("提交 BOM 审核"), __("审核通过 BOM"), __("驳回 BOM")];
	bomLabels.forEach((lbl) => frm.remove_custom_button(lbl));

	if (frm.is_new() || !trackerDetail) {
		return;
	}

	const flags = epower_erp.get_bom_action_flags({
		current_stage: trackerDetail.current_stage,
		active_bom:
			trackerDetail.active_bom ||
			(trackerDetail.linked_documents && trackerDetail.linked_documents.bom) ||
			"",
		bom_name: frm.doc.name,
		bom_docstatus: frm.doc.docstatus,
		bom_review_status: frm.doc.epower_bom_review_status,
		tracker_review_status: trackerDetail.bom_review_status || "",
		bom_owner: frm.doc.owner,
	});

	if (flags.canSubmitForReview) {
		frm.add_custom_button(__("提交 BOM 审核"), () => {
			epower_erp.submit_bom_for_review_dialog({
				bom_name: frm.doc.name,
				revision_no: frm.doc.epower_revision_no,
				default_note: frm.doc.epower_revision_note,
				before_submit: async () => {
					if (frm.is_dirty()) {
						await frm.save();
					}
				},
				on_success: () => frm.reload_doc(),
			});
		});
	}

	if (flags.canReview) {
		frm.add_custom_button(__("审核通过 BOM"), () => {
			epower_erp.approve_bom_action({
				bom_name: frm.doc.name,
				on_success: () => frm.reload_doc(),
			});
		});
		frm.add_custom_button(__("驳回 BOM"), () => {
			epower_erp.reject_bom_dialog({
				bom_name: frm.doc.name,
				on_success: (res) => {
					const nextBom = res.message && res.message.next_draft_bom;
					if (nextBom) {
						frappe.set_route("Form", "BOM", nextBom);
					} else {
						frm.reload_doc();
					}
				},
			});
		});
	}
}

function renderBomTrackerBannerAndDiff(frm) {
	if (!frm.doc.epower_so_line_tracker || frm.is_new()) {
		frm.$wrapper.find(".epower-bom-review-panel").remove();
		return;
	}
	const esc = frappe.utils.escape_html;
	const $panel = ensureBomReviewPanel(frm);
	const reqSeq = (frm._epower_bom_req_seq || 0) + 1;
	frm._epower_bom_req_seq = reqSeq;

	frappe.call({
		method: "epower_erp.api.tracker.get_so_line_tracker_detail",
		args: { tracker_name: frm.doc.epower_so_line_tracker },
		callback(r) {
			if (reqSeq !== frm._epower_bom_req_seq) {
				return;
			}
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
			applyBomFormActionButtons(frm, t);
		},
	});

	if (frm.doc.epower_previous_bom) {
		frappe.call({
			method: "epower_erp.api.bom_review.get_bom_version_diff",
			args: { bom_name: frm.doc.name },
			callback(r) {
				if (reqSeq !== frm._epower_bom_req_seq) {
					return;
				}
				const data = r.message || {};
				$panel.find(".epower-bom-diff-slot").html(
					`<div class="frappe-card p-3 border">
						<div class="font-weight-bold mb-1">${__("BOM 新旧版本差异对比（按单位成品单耗）")}</div>
						<div class="small mb-2">
							<b>对比上一版本：</b>${esc(data.previous_bom || "")} |
							<b>当前产出基数：</b>${data.current_bom_qty || 1} ${esc(data.current_bom_uom || "")} |
							<b>差异摘要：</b>${esc(data.summary || "")}
							${data.revision_note ? ` | <b>改动说明：</b>${esc(data.revision_note)}` : ""}
						</div>
						${epower_erp.render_bom_diff_table(data)}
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
	},
});
