frappe.provide("epower_erp");

epower_erp.BOM_STATUS = {
	DRAFT: "草稿",
	PENDING_REVIEW: "待审核",
	APPROVED: "已通过",
	REJECTED: "已驳回",
};

epower_erp.BOM_EDITABLE_STAGES = [
	"并行研发确认",
	"待物料放行",
	"待BOM起草与审核",
];

epower_erp.get_bom_action_flags = function (ctx) {
	const S = epower_erp.BOM_STATUS;
	const isAdmin =
		frappe.user.has_role("System Manager") || frappe.session.user === "Administrator";
	const canDraftRole = isAdmin || frappe.user.has_role("结构工程师");
	const canReviewRole = isAdmin || frappe.user.has_role("研发主管");
	const stageEditable = epower_erp.BOM_EDITABLE_STAGES.includes(ctx.current_stage || "");
	const trackerStatus = ctx.tracker_review_status || "";
	const trackerApproved = trackerStatus === S.APPROVED;
	const activeBom = ctx.active_bom || "";
	const bomName = ctx.bom_name || "";
	const isActiveBom = Boolean(bomName) && (!activeBom || bomName === activeBom);
	const isDraftDoc = cint(ctx.bom_docstatus || 0) === 0;
	const bomStatus = ctx.bom_review_status || "";

	return {
		isAdmin,
		canDraftNew: canDraftRole && stageEditable && !trackerApproved && !activeBom,
		canSubmitForReview:
			canDraftRole &&
			stageEditable &&
			!trackerApproved &&
			isActiveBom &&
			isDraftDoc &&
			bomStatus === S.DRAFT &&
			trackerStatus !== S.PENDING_REVIEW,
		canReview:
			canReviewRole &&
			stageEditable &&
			!trackerApproved &&
			isActiveBom &&
			isDraftDoc &&
			bomStatus === S.PENDING_REVIEW &&
			trackerStatus === S.PENDING_REVIEW,
	};
};

epower_erp.submit_bom_for_review_dialog = function ({
	bom_name,
	revision_no,
	default_note = "",
	before_submit = null,
	on_success = null,
}) {
	const rev = cint(revision_no || 1);
	frappe.prompt(
		[
			{
				fieldname: "revision_note",
				fieldtype: "Small Text",
				label: __("修订改动说明（驳回后重提必填）"),
				default: default_note || "",
				reqd: rev > 1 ? 1 : 0,
			},
		],
		async (vals) => {
			if (before_submit) {
				await before_submit();
			}
			const r = await frappe.call({
				method: "epower_erp.api.bom_review.submit_bom_for_review",
				freeze: true,
				args: {
					bom_name,
					revision_note: vals.revision_note || "",
				},
			});
			frappe.show_alert({
				message: __("BOM V{0} 已提交研发主管审核", [rev]),
				indicator: "blue",
			});
			if (on_success) {
				await on_success(r);
			}
		},
		__("提交研发主管审核")
	);
};

epower_erp.approve_bom_action = async function ({ bom_name, on_success = null }) {
	const r = await frappe.call({
		method: "epower_erp.api.bom_review.approve_bom",
		freeze: true,
		args: { bom_name },
	});
	frappe.show_alert({
		message: __("BOM {0} 已审核通过并锁定", [bom_name]),
		indicator: "green",
	});
	if (on_success) {
		await on_success(r);
	}
};

epower_erp.reject_bom_dialog = function ({ bom_name, on_success = null }) {
	frappe.prompt(
		[
			{
				fieldname: "reject_reason",
				fieldtype: "Small Text",
				label: __("驳回原因"),
				reqd: 1,
			},
		],
		async (vals) => {
			const r = await frappe.call({
				method: "epower_erp.api.bom_review.reject_bom",
				freeze: true,
				args: {
					bom_name,
					reject_reason: vals.reject_reason,
				},
			});
			const nextBom = r.message && r.message.next_draft_bom;
			if (nextBom) {
				frappe.show_alert({
					message: __("已驳回并生成修订草稿 {0}", [nextBom]),
					indicator: "orange",
				});
			}
			if (on_success) {
				await on_success(r);
			}
		},
		__("驳回物料清单（BOM）")
	);
};

epower_erp.render_bom_diff_table = function (data) {
	const esc = frappe.utils.escape_html;
	const addedRows = (data.added || [])
		.map(
			(x) =>
				`<tr><td><span class="indicator-pill green">新增</span></td><td>${esc(x.item_code)}</td><td>${esc(x.item_name)}</td><td>${x.qty} ${esc(x.uom || "")}</td></tr>`
		)
		.join("");
	const removedRows = (data.removed || [])
		.map(
			(x) =>
				`<tr><td><span class="indicator-pill red">删除</span></td><td>${esc(x.item_code)}</td><td>${esc(x.item_name)}</td><td>${x.qty} ${esc(x.uom || "")}</td></tr>`
		)
		.join("");
	const changedRows = (data.changed || [])
		.map(
			(x) =>
				`<tr><td><span class="indicator-pill orange">单耗变化</span></td><td>${esc(x.item_code)}</td><td>${esc(x.item_name)}</td><td>${x.old_qty} → ${x.new_qty} (${x.delta > 0 ? "+" : ""}${x.delta}) ${esc(x.uom || "")}</td></tr>`
		)
		.join("");

	const rows = addedRows + removedRows + changedRows;
	return `
		<table class="table table-bordered table-sm mb-0">
			<thead><tr><th>变更类型</th><th>物料编码</th><th>物料名称</th><th>单位成品单耗变化（库存单位）</th></tr></thead>
			<tbody>${rows || '<tr><td colspan="4" class="text-muted text-center">按单位成品单耗折算后与上一版本无差异</td></tr>'}</tbody>
		</table>
	`;
};
