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
			const html = `
				<div class="mb-3">
					<div><b>当前版本：</b>${esc(data.current_bom || "")}（V${data.revision_no || 1} / ${esc(data.review_status || "")}）</div>
					<div><b>上一版本：</b>${esc(data.previous_bom || "无（初版）")}</div>
					<div><b>当前产出基数：</b>${data.current_bom_qty || 1} ${esc(data.current_bom_uom || "")}</div>
					${data.reject_reason ? `<div class="text-danger"><b>驳回原因：</b>${esc(data.reject_reason)}</div>` : ""}
					${data.revision_note ? `<div><b>修订改动说明：</b>${esc(data.revision_note)}</div>` : ""}
					<div><b>差异摘要：</b>${esc(data.summary || "")}</div>
				</div>
				${epower_erp.render_bom_diff_table(data)}
			`;
			frappe.msgprint({ title: __("BOM 版本差异对比"), message: html, wide: true });
		},
	});
}

function openReminderStatusModal(trackerName) {
	frappe.call({
		method: "epower_erp.api.reminders.get_reminder_status_for_tracker",
		freeze: true,
		args: { tracker_name: trackerName },
		callback(r) {
			const data = r.message || {};
			const esc = frappe.utils.escape_html;
			const timerRows = (data.timers || [])
				.map(
					(t) => `
					<tr>
						<td>${cint(t.is_active) ? '<span class="indicator-pill blue">活跃</span>' : '<span class="indicator-pill gray">已关闭</span>'}</td>
						<td>${esc(t.node_label || "")}</td>
						<td>${esc(t.owner_role || "")}</td>
						<td>${esc(t.entered_at || "")}</td>
						<td>${esc(t.next_remind_at || "")}</td>
						<td>${t.remind_count || 0}</td>
						<td>${cint(t.is_escalated) ? '<span class="indicator-pill orange">已升级</span>' : "否"}</td>
					</tr>
				`
				)
				.join("");
			const logRows = (data.logs || [])
				.map(
					(l) => `
					<tr>
						<td>${esc(l.sent_at || "")}</td>
						<td>${esc(l.log_type || "")}</td>
						<td>${esc(l.channel || "")}</td>
						<td>${esc(l.delivery_status || "")}</td>
						<td>${esc(l.node_label || "")}</td>
						<td>${esc(l.summary || l.error_message || "")}</td>
					</tr>
				`
				)
				.join("");
			const html = `
				<div class="mb-3">
					<div class="font-weight-bold mb-1">单单独立催办计时器</div>
					<table class="table table-bordered table-sm mb-3">
						<thead><tr><th>状态</th><th>待办节点</th><th>责任岗位</th><th>进入时间</th><th>下次催办</th><th>已催次数</th><th>超时升级</th></tr></thead>
						<tbody>${timerRows || '<tr><td colspan="7" class="text-center text-muted">暂无计时器记录</td></tr>'}</tbody>
					</table>
					<div class="font-weight-bold mb-1">催办与升级投递记录</div>
					<table class="table table-bordered table-sm mb-0">
						<thead><tr><th>时间</th><th>类型</th><th>通道</th><th>状态</th><th>节点</th><th>摘要</th></tr></thead>
						<tbody>${logRows || '<tr><td colspan="6" class="text-center text-muted">暂无催办投递记录</td></tr>'}</tbody>
					</table>
				</div>
			`;
			frappe.msgprint({ title: __("单单独立催办与升级记录"), message: html, wide: true });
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
	onload(frm) {
		if (!frm._epower_realtime_bound) {
			frm._epower_realtime_bound = true;
			frappe.realtime.on("epower_tracker_updated", (data) => {
				if (data && data.tracker === frm.doc.name && !frm.is_dirty()) {
					frm.reload_doc();
				}
			});
		}
	},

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
		frm.add_custom_button(__("查看催办记录"), () => {
			openReminderStatusModal(frm.doc.name);
		});

		const isAdmin = frappe.user.has_role("System Manager") || frappe.session.user === "Administrator";

		if ((isAdmin || frappe.user.has_role("研发工程")) && frm.doc.current_stage !== "已取消") {
			frm.add_custom_button(__("提交符方确认"), () => openConfirmationDialog(frm, "spec"), __("研发与放行"));
		}
		if ((isAdmin || frappe.user.has_role("研发项目")) && frm.doc.current_stage !== "已取消") {
			frm.add_custom_button(__("提交样板确认"), () => openConfirmationDialog(frm, "sample"), __("研发与放行"));
		}

		const canReleaseStage = frm.doc.current_stage === "待物料放行";
		if ((isAdmin || frappe.user.has_role("工程文员")) && canReleaseStage) {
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

		const bomButtons = [
			__("起草物料清单（BOM）"),
			__("打开当前 BOM"),
			__("查看 BOM 版本差异"),
			__("提交 BOM 审核"),
			__("审核通过 BOM"),
			__("驳回 BOM"),
		];
		bomButtons.forEach((lbl) => frm.remove_custom_button(lbl, __("BOM 协同")));

		const applyTrackerBomButtons = (activeBomInfo) => {
			bomButtons.forEach((lbl) => frm.remove_custom_button(lbl, __("BOM 协同")));
			const activeBom = frm.doc.active_bom || "";
			const bomInfo = activeBomInfo || {};
			const flags = epower_erp.get_bom_action_flags({
				current_stage: frm.doc.current_stage,
				active_bom: activeBom,
				bom_name: activeBom,
				bom_docstatus: bomInfo.docstatus || 0,
				bom_review_status: bomInfo.epower_bom_review_status || frm.doc.bom_review_status,
				tracker_review_status: frm.doc.bom_review_status,
				bom_owner: bomInfo.owner || "",
			});

			if (flags.canDraftNew) {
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
			}

			if (activeBom) {
				frm.add_custom_button(
					__("打开当前 BOM"),
					() => frappe.set_route("Form", "BOM", activeBom),
					__("BOM 协同")
				);
				frm.add_custom_button(
					__("查看 BOM 版本差异"),
					() => openBomDiffModal(activeBom),
					__("BOM 协同")
				);
			}

			if (flags.canSubmitForReview) {
				frm.add_custom_button(
					__("提交 BOM 审核"),
					() => {
						epower_erp.submit_bom_for_review_dialog({
							bom_name: activeBom,
							revision_no: bomInfo.epower_revision_no || 1,
							default_note: bomInfo.epower_revision_note || "",
							on_success: () => frm.reload_doc(),
						});
					},
					__("BOM 协同")
				);
			}

			if (flags.canReview) {
				frm.add_custom_button(
					__("审核通过 BOM"),
					() => {
						epower_erp.approve_bom_action({
							bom_name: activeBom,
							on_success: () => frm.reload_doc(),
						});
					},
					__("BOM 协同")
				);
				frm.add_custom_button(
					__("驳回 BOM"),
					() => {
						epower_erp.reject_bom_dialog({
							bom_name: activeBom,
							on_success: () => frm.reload_doc(),
						});
					},
					__("BOM 协同")
				);
			}
		};

		if (frm.doc.active_bom) {
			const reqSeq = (frm._epower_tracker_req_seq || 0) + 1;
			frm._epower_tracker_req_seq = reqSeq;
			frappe.call({
				method: "epower_erp.api.tracker.get_so_line_tracker_detail",
				args: { tracker_name: frm.doc.name },
				callback(r) {
					if (reqSeq !== frm._epower_tracker_req_seq) {
						return;
					}
					const detail = r.message || {};
					applyTrackerBomButtons(detail.active_bom_info || null);
				},
			});
		} else {
			applyTrackerBomButtons(null);
		}

		const procLabels = [
			__("核算净缺口并生成 PR"),
			__("录入采购单价与供应商"),
			__("按供应商拆单生成 PO"),
			__("核对并提交 PO"),
			__("打开采购请购单（PR）"),
			__("打开关联采购订单（PO）"),
		];
		procLabels.forEach((lbl) => frm.remove_custom_button(lbl, __("采购协同")));

		const stage = frm.doc.current_stage || "";
		const isPurchasing =
			isAdmin || frappe.user.has_role("开发采购") || frappe.user.has_role("执行采购");

		if ((isAdmin || frappe.user.has_role("计划员")) && stage === "待采购请购") {
			frm.add_custom_button(
				__("核算净缺口并生成 PR"),
				() => {
					epower_erp.open_net_shortage_pr_dialog({
						replace_material_request: frm.doc.material_request || null,
						tracker_name: frm.doc.name,
						default_required_date: frm.doc.delivery_date,
						on_success: () => frm.reload_doc(),
					});
				},
				__("采购协同")
			);
		}

		if (
			(isAdmin || frappe.user.has_role("开发采购")) &&
			frm.doc.material_request &&
			["待单价录入", "待执行采购"].includes(stage)
		) {
			frm.add_custom_button(
				__("录入采购单价与供应商"),
				() => {
					epower_erp.open_pr_pricing_dialog({
						tracker_name: frm.doc.name,
						on_success: () => frm.reload_doc(),
					});
				},
				__("采购协同")
			);
		}

		if (
			(isAdmin || frappe.user.has_role("执行采购")) &&
			frm.doc.material_request &&
			["待单价录入", "待执行采购"].includes(stage)
		) {
			frm.add_custom_button(
				__("按供应商拆单生成 PO"),
				() => {
					epower_erp.convert_pr_to_pos_action({
						tracker_name: frm.doc.name,
						on_success: () => frm.reload_doc(),
					});
				},
				__("采购协同")
			);
			if (frm.doc.linked_purchase_orders) {
				frm.add_custom_button(
					__("核对并提交 PO"),
					() => {
						epower_erp.open_submit_pos_dialog({
							tracker_name: frm.doc.name,
							on_success: () => frm.reload_doc(),
						});
					},
					__("采购协同")
				);
			}
		}

		if (frm.doc.material_request && (isPurchasing || frappe.user.has_role("计划员"))) {
			frm.add_custom_button(
				__("打开采购请购单（PR）"),
				() => frappe.set_route("Form", "Material Request", frm.doc.material_request),
				__("采购协同")
			);
		}

		if (frm.doc.linked_purchase_orders && isPurchasing) {
			const poList = String(frm.doc.linked_purchase_orders || "")
				.split(",")
				.map((s) => s.trim())
				.filter(Boolean);
			if (poList.length) {
				frm.add_custom_button(
					__("打开关联采购订单（PO）"),
					() => frappe.set_route("Form", "Purchase Order", poList[0]),
					__("采购协同")
				);
			}
		}
	},
});
