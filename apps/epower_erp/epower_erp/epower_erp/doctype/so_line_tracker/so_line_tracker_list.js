const STAGE_COLORS = {
	"并行研发确认": "orange",
	"待物料放行": "blue",
	"待BOM起草与审核": "purple",
	"待采购请购": "yellow",
	"待单价录入": "yellow",
	"待执行采购": "cyan",
	"采购完成": "green",
	"齐料完成": "green",
	"已取消": "red",
};

frappe.listview_settings["SO Line Tracker"] = {
	add_fields: [
		"current_stage",
		"spec_confirm_status",
		"sample_confirm_status",
		"blocking_reason",
		"current_owner_roles",
	],
	get_indicator(doc) {
		const color = STAGE_COLORS[doc.current_stage] || "gray";
		return [__(doc.current_stage), color, `current_stage,=,${doc.current_stage}`];
	},
};
