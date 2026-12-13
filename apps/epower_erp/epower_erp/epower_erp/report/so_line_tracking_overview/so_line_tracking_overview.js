frappe.query_reports["SO Line Tracking Overview"] = {
	filters: [
		{
			fieldname: "sales_order",
			label: __("销售订单（SO）"),
			fieldtype: "Link",
			options: "Sales Order",
		},
		{
			fieldname: "customer",
			label: __("客户"),
			fieldtype: "Link",
			options: "Customer",
		},
		{
			fieldname: "item_code",
			label: __("成品编码"),
			fieldtype: "Link",
			options: "Item",
		},
		{
			fieldname: "current_stage",
			label: __("当前阶段"),
			fieldtype: "Select",
			options: "\n并行研发确认\n待物料放行\n待BOM起草与审核\n待采购请购\n待单价录入\n待执行采购\n采购完成\n齐料完成\n已取消",
		},
	],
};
