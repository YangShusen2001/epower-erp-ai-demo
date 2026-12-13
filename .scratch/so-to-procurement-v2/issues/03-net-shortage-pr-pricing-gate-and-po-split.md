# 03: 原生库存净缺口 PR 转化、单价录入硬卡控与按供应商拆单提交 PO

**What to build:** 打通从已审物料清单（BOM）到正式提交采购订单（PO）的完整确定性单据转化闭环：计划员在 BOM 审核通过后一键基于 ERPNext 原生库存与在途核算净缺口（Net Shortage）并生成采购请购单（PR，齐料自动结单不建零数量请购）；开发采购仅针对缺口物料录入有效采购单价与供应商（展示历史采购价供参考不自动覆盖）；执行采购受后端硬卡控约束（缺有效单价或未定供应商禁止执行采购），校验通过后按供应商自动拆/合并生成多张采购订单（PO）并在 ERPNext 内正式 Submit。

**Blocked by:** 02: 并行符方 & 样板确认、物料放行/退回与 BOM 硬卡控驳回重审

**Status:** ready-for-agent

- [x] 仅在关联物料清单（BOM）审核通过后才允许计划员为销售订单行（SO Line）生成采购请购单（PR，映射 ERPNext `Material Request`），否则后端拦截
- [x] 净缺口核算直接读取 ERPNext 原生 `Bin` 可用库存与在途采购数量（支持通过原生 `Stock Entry` 录入期初库存），按 `max(0, 毛需求 - 可用库存 - 准时在途)` 计算缺口；所有物料净缺口均为 0 时自动标记该成品行“齐料完成”且不创建零数量请购行
- [x] 计划员可在采购请购单（PR）填写物料需用日，未填写时自动沿用所属销售订单（SO）交期
- [x] 开发采购针对存在净缺口的请购物料录入有效采购单价（写入 `Item Price`）与指定供应商，页面展示历史采购价作为参考且不自动代填确认值
- [x] 执行采购转化或提交采购订单（PO）时，后端强拦截任何缺少有效采购单价或未指定供应商的请购行并记录明确阻塞原因
- [x] 校验通过后，系统按指定供应商自动拆分或合并请购行生成一张或多张采购订单（PO）；执行采购核对后可在 ERPNext 内正式 Submit（不触发向真实供应商外发邮件），同时更新 `SO Line Tracker` 为采购完成并关联全部 PO
- [x] 非采购岗位与非管理员访问订单追踪或单据接口时严格屏蔽采购单价与采购订单金额字段
- [x] 净缺口公式单测、齐料短路测试、缺价/缺供应商硬拦截测试、按供应商拆合 PO 测试与金额权限隔离测试全部通过

## Comments

### 2026-12-13 Implementation, Verification & Two-Axis Code Review
- **Implemented Modules**:
  - Pure rules & RBAC redaction: `apps/epower_erp/epower_erp/rules/procurement.py`, `apps/epower_erp/epower_erp/rules/rbac.py` (`MATERIAL_REQUEST_ITEM_SENSITIVE_FIELDS`, expanded `SENSITIVE_PAYLOAD_KEYS`).
  - DocType & permissions: `so_line_tracker.json` (`无需采购` pricing status option), `apps/epower_erp/epower_erp/setup/install.py` (custom fields on `Material Request`, `Material Request Item`, `Purchase Order`, `Purchase Order Item`, `permlevel=1` on pricing fields, and RBAC grants for `计划员`/`开发采购`/`执行采购`).
  - Controllers & Whitelisted APIs: `apps/epower_erp/epower_erp/controllers/procurement.py`, `apps/epower_erp/epower_erp/api/procurement.py`, `apps/epower_erp/epower_erp/api/tracker.py`, `apps/epower_erp/epower_erp/hooks.py`, `so_line_tracking_overview.py`.
  - Desk UI: `apps/epower_erp/epower_erp/public/js/procurement_actions.js`, `material_request.js`, `purchase_order.js`, `so_line_tracker.js`.
- **Two-Axis `/code-review` Fixes Applied**:
  - Removed confirmed unit price values from `SO Line Tracker History.note` so non-purchasing roles never see prices in tracker history.
  - Enabled `on_material_request_before_submit` validation during Frappe `submit()` (`_action == "submit"`), enforced PR-line pricing checks even when `material_request_item` is omitted on tracked POs, cleared expired `valid_upto` on `Item Price` upsert, validated company/currency consistency on multi-PR merge, checked ordered `qty >= mr_item.qty` before marking `采购完成`, aligned Desk UI wording with `CONTEXT.md` (`暂无历史采购价`), and deduplicated `build_pr_pricing_states` / `query_linked_pos_for_tracker`.
- **Automated Verification (`.\scripts\test.ps1 -Mode all` after final edit)**:
  - `node --check` on `so_line_tracker.js`, `procurement_actions.js`, `material_request.js`, `purchase_order.js`: passed.
  - `pytest -v`: **28/28 passed** (`test_procurement_rules.py`, `test_rbac_rules.py`, `test_frappe_metadata_and_compose.py`, `test_bom_review_rules.py`, `test_rd_workflow_rules.py`, `test_setup_defaults.py`, `test_so_tracking_rules.py`).
  - `mypy apps/epower_erp/epower_erp tests/unit`: **0 issues in 44 source files**.
  - `ruff check apps/epower_erp tests`: **All checks passed**.
  - Container `bench --site erp.localhost run-tests --app epower_erp`: **Ran 11 tests in 100.315s -> OK** (including native `Stock Entry` + `Bin` + on-time vs late PO net shortage, zero-shortage short-circuit, historical price reference without auto-fill, hard PO gate + `SO Line Tracker` blocker logging, supplier split/merge + zero `Email Queue` submit, and 7-role non-purchasing price/amount redaction).
