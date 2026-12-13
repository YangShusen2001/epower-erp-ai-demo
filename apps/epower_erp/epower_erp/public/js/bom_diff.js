frappe.provide("epower_erp");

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
			<thead><tr><th>变更类型</th><th>物料编码</th><th>物料名称</th><th>数量变化</th></tr></thead>
			<tbody>${rows || '<tr><td colspan="4" class="text-muted text-center">与上一版本明细无差异</td></tr>'}</tbody>
		</table>
	`;
};
