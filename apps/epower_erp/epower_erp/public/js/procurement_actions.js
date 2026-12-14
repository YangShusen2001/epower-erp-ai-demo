frappe.provide("epower_erp");

epower_erp.open_net_shortage_pr_dialog = function ({
	tracker_name,
	default_required_date,
	replace_material_request = null,
	on_success = null,
}) {
	const esc = frappe.utils.escape_html;
	const renderPreviewTable = (data) => {
		const lines = data.lines || [];
		const rowsHtml = lines
			.map((line) => {
				const shortageBadge =
					line.net_shortage > 0
						? `<span class="indicator-pill orange">${line.net_shortage}</span>`
						: `<span class="indicator-pill green">0（齐料）</span>`;
				return `
					<tr>
						<td>${esc(line.item_code)}</td>
						<td>${esc(line.item_name)}</td>
						<td>${esc(line.uom)}</td>
						<td>${line.gross_qty}</td>
						<td>${line.available_qty}</td>
						<td>${line.on_time_ordered_qty}</td>
						<td>${shortageBadge}</td>
						<td>${esc(line.required_date || "")}</td>
					</tr>
				`;
			})
			.join("");
		const readyNote = data.is_materials_ready
			? `<div class="alert alert-success py-2 mb-2">全部子物料净缺口为 0，确认后将直接标记为「齐料完成」且不生成零数量请购单。</div>`
			: `<div class="alert alert-info py-2 mb-2">仅将净缺口大于 0 的物料写入采购请购单（PR）。</div>`;
		return `
			${replace_material_request ? `<div class="alert alert-warning">共享在途已取消。确认后将撤销原请购单 ${esc(replace_material_request)} 并按最新缺口重新核算。请先撤销关联采购订单及草稿。</div>` : ""}
			${readyNote}
			<table class="table table-bordered table-sm mb-0">
				<thead>
					<tr>
						<th>物料编码</th>
						<th>物料名称</th>
						<th>单位</th>
						<th>毛需求</th>
						<th>可用库存</th>
						<th>准时在途</th>
						<th>净缺口</th>
						<th>需用日</th>
					</tr>
				</thead>
				<tbody>${rowsHtml || '<tr><td colspan="8" class="text-center text-muted">无物料明细</td></tr>'}</tbody>
			</table>
		`;
	};

	frappe.call({
		method: "epower_erp.api.procurement.preview_net_shortage",
		freeze: true,
		args: {
			tracker_name,
			required_date: default_required_date || null,
		},
		callback(r) {
			const preview = r.message || {};
			const d = new frappe.ui.Dialog({
				title: __("原生库存净缺口核算与生成采购请购单（PR）"),
				size: "large",
				fields: [
					{
						fieldname: "required_date",
						fieldtype: "Date",
						label: __("物料需用日（留空默认沿用销售订单交期）"),
						default: preview.required_date || default_required_date || "",
					},
					{
						fieldname: "preview_html",
						fieldtype: "HTML",
						options: `<div class="epower-shortage-preview">${renderPreviewTable(preview)}</div>`,
					},
				],
				primary_action_label: preview.is_materials_ready
					? __("确认标记齐料完成")
					: __("确认生成采购请购单（PR）"),
				async primary_action(vals) {
					const res = await frappe.call({
						method: "epower_erp.api.procurement.generate_pr_for_tracker",
						freeze: true,
						args: {
							tracker_name,
							replace_material_request,
							required_date: vals.required_date || null,
						},
					});
					const msg = res.message || {};
					d.hide();
					if (msg.materials_ready) {
						frappe.show_alert({
							message: __("净缺口全为 0，已自动标记「齐料完成」"),
							indicator: "green",
						});
					} else {
						frappe.show_alert({
							message: __("已生成采购请购单 {0}", [msg.material_request || ""]),
							indicator: "blue",
						});
					}
					if (on_success) {
						await on_success(msg);
					}
				},
			});

			d.fields_dict.required_date.$input.on("change", () => {
				const nextDate = d.get_value("required_date");
				frappe.call({
					method: "epower_erp.api.procurement.preview_net_shortage",
					args: { tracker_name, required_date: nextDate || null },
					callback(res2) {
						const p2 = res2.message || {};
						d.$wrapper.find(".epower-shortage-preview").html(renderPreviewTable(p2));
						d.set_primary_action_label(
							p2.is_materials_ready
								? __("确认标记齐料完成")
								: __("确认生成采购请购单（PR）")
						);
					},
				});
			});
			d.show();
		},
	});
};

epower_erp.open_pr_pricing_dialog = function ({ tracker_name, on_success = null }) {
	const esc = frappe.utils.escape_html;
	frappe.call({
		method: "epower_erp.api.procurement.get_pr_pricing_workbench",
		freeze: true,
		args: { tracker_name },
		callback(r) {
			const data = r.message || {};
			const items = data.items || [];
			if (!items.length) {
				frappe.msgprint(__("当前采购请购单没有需要录入单价的缺口物料。"));
				return;
			}

			const rowsHtml = items
				.map((item, idx) => {
					const histText =
						(item.historical_prices || [])
							.map(
								(h) =>
									`${esc(h.source)} ${esc(h.reference)}（${esc(h.supplier || "通用")}）：${esc(h.currency)} ${h.rate}`
							)
							.join("<br/>") || '<span class="text-muted">暂无历史采购价</span>';
					const confirmedVal =
						item.confirmed_rate !== null && item.confirmed_rate !== undefined
							? String(item.confirmed_rate)
							: "";
					const supVal = item.designated_supplier || "";
					return `
						<tr data-row-idx="${idx}" data-mri="${esc(item.material_request_item)}" data-item-code="${esc(item.item_code)}">
							<td>
								<div><b>${esc(item.item_code)}</b></div>
								<div class="small text-muted">${esc(item.item_name)}</div>
							</td>
							<td>${item.qty} ${esc(item.uom)}</td>
							<td class="small">${histText}</td>
							<td>
								<input type="text" class="form-control input-sm epower-supplier-input" value="${esc(supVal)}" placeholder="输入供应商名称" />
							</td>
							<td>
								<input type="number" step="0.01" min="0" class="form-control input-sm epower-rate-input" value="${esc(confirmedVal)}" placeholder="请人工核价录入" />
							</td>
						</tr>
					`;
				})
				.join("");

			const d = new frappe.ui.Dialog({
				title: __("开发采购单价与供应商录入（历史价仅供参考）"),
				size: "extra-large",
				fields: [
					{
						fieldname: "pricing_table_html",
						fieldtype: "HTML",
						options: `
							<div class="alert alert-warning py-2 mb-2">
								历史采购价仅作参考，系统不会自动代填或覆盖核定单价；请逐项确认供应商与有效单价。
							</div>
							<table class="table table-bordered table-sm mb-0 epower-pricing-table">
								<thead>
									<tr>
										<th>缺口物料</th>
										<th>请购数量</th>
										<th>历史采购价参考</th>
										<th>指定供应商</th>
										<th>核定采购单价（${esc(data.currency)}）</th>
									</tr>
								</thead>
								<tbody>${rowsHtml}</tbody>
							</table>
						`,
					},
				],
				primary_action_label: __("保存单价与供应商"),
				async primary_action() {
					const entries = [];
					d.$wrapper.find(".epower-pricing-table tbody tr").each((_, tr) => {
						const $tr = $(tr);
						const supplier = String($tr.find(".epower-supplier-input").val() || "").trim();
						const rawRate = String($tr.find(".epower-rate-input").val() || "").trim();
						if (supplier || rawRate) {
							entries.push({
								material_request_item: $tr.attr("data-mri"),
								item_code: $tr.attr("data-item-code"),
								supplier,
								currency: data.currency,
								unit_price: rawRate ? Number(rawRate) : null,
							});
						}
					});
					const res = await frappe.call({
						method: "epower_erp.api.procurement.record_pr_item_pricing",
						freeze: true,
						args: {
							tracker_name,
							items: entries,
						},
					});
					d.hide();
					const msg = res.message || {};
					frappe.show_alert({
						message: msg.is_ready
							? __("采购单价与供应商已录入齐备，流转至「待执行采购」")
							: __("已保存部分单价，仍有 {0} 项待补齐", [msg.missing_count || 0]),
						indicator: msg.is_ready ? "green" : "orange",
					});
					if (on_success) {
						await on_success(msg);
					}
				},
			});
			d.show();
		},
	});
};

epower_erp.convert_pr_to_pos_action = async function ({ tracker_name, on_success = null }) {
	const r = await frappe.call({
		method: "epower_erp.api.procurement.convert_pr_to_purchase_orders",
		freeze: true,
		args: { tracker_name },
	});
	const pos = (r.message && r.message.purchase_orders) || [];
	const names = pos.map((p) => `${p.name}（${p.supplier}）`).join("，");
	frappe.show_alert({
		message: __("已按供应商拆单生成 {0} 张采购订单草稿：{1}", [pos.length, names]),
		indicator: "green",
	});
	if (on_success) {
		await on_success(r.message || {});
	}
};

epower_erp.open_submit_pos_dialog = function ({ tracker_name, on_success = null }) {
	const esc = frappe.utils.escape_html;
	frappe.call({
		method: "epower_erp.api.procurement.get_procurement_detail",
		freeze: true,
		args: { tracker_name },
		callback(r) {
			const data = r.message || {};
			const draftPos = (data.purchase_orders || []).filter((p) => cint(p.docstatus) === 0);
			if (!draftPos.length) {
				frappe.msgprint(__("当前没有待提交的采购订单草稿。"));
				return;
			}
			const rowsHtml = draftPos
				.map(
					(po) => `
					<tr>
						<td><input type="checkbox" class="epower-po-check" value="${esc(po.name)}" checked /></td>
						<td><a href="/app/purchase-order/${encodeURIComponent(po.name)}">${esc(po.name)}</a></td>
						<td>${esc(po.supplier)}</td>
						<td>${esc(po.schedule_date || "")}</td>
						<td>${po.grand_total !== undefined ? `${po.grand_total} ${esc(po.currency || "")}` : "-"}</td>
					</tr>
				`
				)
				.join("");

			const d = new frappe.ui.Dialog({
				title: __("核对并正式提交采购订单（PO）"),
				size: "large",
				fields: [
					{
						fieldname: "po_table_html",
						fieldtype: "HTML",
						options: `
							<div class="alert alert-info py-2 mb-2">
								在 ERPNext 内正式 Submit 采购订单后将完成本次采购闭环，系统不会向外部真实供应商发送邮件。
							</div>
							<table class="table table-bordered table-sm mb-0">
								<thead><tr><th>选择</th><th>采购订单号</th><th>供应商</th><th>预计交期</th><th>订单金额</th></tr></thead>
								<tbody>${rowsHtml}</tbody>
							</table>
						`,
					},
				],
				primary_action_label: __("正式提交选中 PO"),
				async primary_action() {
					const selected = [];
					d.$wrapper.find(".epower-po-check:checked").each((_, el) => {
						selected.push(String($(el).val() || ""));
					});
					const res = await frappe.call({
						method: "epower_erp.api.procurement.submit_purchase_orders",
						freeze: true,
						args: { po_names: selected },
					});
					d.hide();
					frappe.show_alert({
						message: __("已正式提交 {0} 张采购订单", [selected.length]),
						indicator: "green",
					});
					if (on_success) {
						await on_success(res.message || {});
					}
				},
			});
			d.show();
		},
	});
};
