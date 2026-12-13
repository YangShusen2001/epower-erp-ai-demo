# 02: 并行符方 & 样板确认、物料放行/退回与 BOM 硬卡控驳回重审

**What to build:** 打通研发准备到物料清单（BOM）审核的完整垂直闭环：研发工程（符方）与研发项目（样板确认）并行提交各自确认结果与原生附件并互看状态备注；工程文员仅在双确认齐备后可执行物料放行，或填写原因将任务退回研发补做确认；结构工程师可提前起草物料清单（BOM），研发主管审核时后端强拦截未完成双确认与物料放行的 BOM，支持多轮驳回修订并在重审时对比相邻版本的新增、删除与单耗变化。

**Blocked by:** 01: 搭建 ERPNext + `epower_erp` 中文底座、9 岗位 RBAC 与 SO 多行追踪

**Status:** ready-for-agent

- [x] 研发工程人员可提交指定销售订单行（SO Line）的符方（研发工程规格确认）结果、备注及 ERPNext 原生附件（支持 PDF/PNG/JPEG），研发项目人员可并行提交样板确认及原生附件，双方页面均可实时看到对方状态与备注
- [x] 工程文员仅在某条销售订单行（SO Line）的符方与样板确认均已通过时才允许执行物料放行；任意一项未通过时后端强制拒绝放行
- [x] 工程文员可在物料放行节点填写退回原因将任务退回给研发补做确认，退回记录与原因留痕，并驱动对应研发确认状态回到待确认
- [x] 结构工程师可在物料放行前后起草与编辑物料清单（BOM）子物料及单耗，并可上传原生附件；结构工程师不可审核通过自己创建的 BOM
- [x] 研发主管审核提交物料清单（BOM）时，后端控制器强拦截任何未同时完成符方、样板确认与物料放行的操作并抛出明确阻塞原因
- [x] 研发主管可驳回物料清单（BOM）并填写驳回原因，任务退回结构工程师保留原明细继续修订（需填写改动说明）；重审视图清晰展示新旧版本之间的新增项、删除项与单耗变化，历史版本与驳回记录完整保留
- [x] 覆盖纯规则单测与容器内单据集成测试：验证并行双确认门禁、放行退回、BOM 未放行硬拦截、多轮驳回版本差异计算与岗位越权拦截全部通过

## Comments

### 2026-12-13 Dual-Layer & Browser E2E Verification
- **Dual-Layer Automated Tests (`scripts/test.ps1 -Mode all`)**:
  - Local Python 3.12 unit suite (`pytest -v`): **21/21 passed** (`test_rd_workflow_rules.py`, `test_bom_review_rules.py`, `test_setup_defaults.py`, `test_rbac_rules.py`, `test_so_tracking_rules.py`, `test_frappe_metadata_and_compose.py`).
  - `mypy` (40 files, 0 issues) and `ruff` (all checks passed).
  - Container integration suite (`bench --site erp.localhost run-tests --app epower_erp`): **Ran 6 tests in 76.643s -> OK**.
- **Live Browser Business-Flow Verification (`http://127.0.0.1:8080`, preserving `树森科技演示有限公司`)**:
  - Verified full multi-role Desk UI workflow on `SOLT-SAL-ORD-2026-00002-1`: `rd-spec@epower.local` (符方 + `sample-spec.pdf`) → `rd-sample@epower.local` (mutual visibility + 样板确认 + `sample-photo.png`) → `doc-clerk@epower.local` (退回研发补确认 resetting 样板确认 to 待确认) → `rd-sample` re-confirms & `doc-clerk` executes 物料放行 → `struct-eng@epower.local` drafts `BOM-DEMO-FG-LOCK-01-001` & submits (Submit/Approve hidden) → `rd-lead@epower.local` rejects → `struct-eng` revises `BOM-DEMO-FG-LOCK-01-002` with 改动说明 → `rd-lead` verifies inline BOM diff table (新增 `DEMO-RM-NUT`, 删除 `DEMO-RM-SCREW`, 单耗变化 `DEMO-RM-STEEL: 2 → 3`) and approves → tracker advances to `待采购请购` with 4-step `BOM 审核日志`.

### 2026-12-13 Code Review Fixes (P1 #1-2, P2 #3-6) & V1 -> V2 -> V3 Regression Verification
- **P1/P2 Fixes Implemented**:
  - **P1-1 (`validate_bom_draft_allowed`)**: Blocks creating or saving draft BOMs once `bom_review_status == 已通过` or creating duplicate drafts that overwrite an active BOM; enforced across `controllers/bom.py` (`on_bom_validate`, `on_bom_update`) and `api/bom_review.py` (`create_bom_draft_for_tracker`).
  - **P1-2 (`validate_bom_submit_allowed`, `validate_bom_approve_allowed`, `validate_bom_reject_allowed`)**: Enforces editable stage (`并行研发确认` / `待物料放行` / `待BOM起草与审核`), `target_bom == active_bom`, and strict review status transitions across `api/bom_review.py` and `controllers/bom.py` (`on_bom_before_submit`); blocks cancelled/post-BOM rewinds.
  - **P2-3 (`compute_bom_version_diff`)**: Normalizes component consumption per 1 finished-good unit in stock UOM (`stock_qty / bom_qty`, honoring BOM output `quantity` and `conversion_factor`) in `rules/bom_review.py`, `controllers/bom.py`, `api/bom_review.py`, and `public/js/bom_diff.js`.
  - **P2-4 (`apply_material_release_return`)**: Restricts `return_material_release` strictly to `STAGE_PENDING_RELEASE` (`待物料放行`) in `rules/rd_workflow.py` and hides release/return buttons outside `待物料放行` in `so_line_tracker.js`.
  - **P2-5 (`reject_bom`)**: Uses `frappe.copy_doc(bom)` + `_copy_bom_attachments` so cloned revision drafts preserve `quantity`, `uom`, child table metadata (`description`, `source_warehouse`, `conversion_factor`, `operations`, `scrap_items`, etc.), owner, and attached native `File` records.
  - **P2-6 (`bom_diff.js`, `bom.js`, `so_line_tracker.js`, `api/tracker.py`)**: Extended `get_so_line_tracker_detail` with `active_bom_info` and unified button visibility (`get_bom_action_flags`) and submit/approve/reject dialogs across both `BOM` and `SO Line Tracker` Desk forms.
- **Re-Verified Automated Suite (`scripts/test.ps1 -Mode all`)**:
  - `node --check`: passed (`bom_diff.js`, `bom.js`, `so_line_tracker.js`).
  - `pytest tests/unit -v`: **23 passed** (including per-unit diff with `盒 = 10 Nos` + batch `quantity = 10`, stage/status guards, and `V1 -> V2 -> V3` chain).
  - `mypy`: **0 issues** in 40 source files; `ruff`: **All checks passed**.
  - Container integration suite (`bench --site erp.localhost run-tests --app epower_erp`): **Ran 7 tests -> OK** (including `test_bom_v1_v2_v3_consecutive_rejections_unit_diff_and_post_approval_lock`).
- **Live Browser `V1 -> V2 -> V3` Verification (`http://127.0.0.1:8080`, `SOLT-SAL-ORD-2026-00003-1`, preserving `SAL-ORD-2026-00002`)**:
  - Verified `doc-clerk@epower.local` does not see `执行物料放行` / `退回研发补确认` in `并行研发确认`, and sees both in `待物料放行`.
  - Verified `V1` (`BOM-DEMO-FG-LOCK-01-003`) -> 1st rejection -> `V2` (`BOM-DEMO-FG-LOCK-01-004`, qty `10`, `DEMO-RM-SCREW = 4 盒`, inline diff `DEMO-RM-STEEL: 2 → 2.5`, screw unchanged) -> 2nd rejection -> `V3` (`BOM-DEMO-FG-LOCK-01-005`, `quantity = 10` & `盒` UOM preserved, `DEMO-RM-SCREW = 5 盒`, added `DEMO-RM-NUT = 10`, inline diff `DEMO-RM-SCREW: 4 → 5`, `DEMO-RM-NUT: +1`) -> approved & locked at `待采购请购` with no remaining BOM edit/review actions.
