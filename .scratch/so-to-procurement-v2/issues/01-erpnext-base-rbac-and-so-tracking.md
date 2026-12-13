# 01: 搭建 ERPNext + `epower_erp` 中文底座、9 岗位 RBAC 与 SO 多行追踪

**What to build:** 建立可一键启动的简体中文 ERPNext + 自定义应用 `epower_erp` 运行底座与 9 岗位 + 管理员真实权限隔离体系，并打通销售跟单人工录入多成品行销售订单（SO）后，系统自动为每条销售订单行（SO Line）生成独立 `SO Line Tracker` 且各岗位可在追踪视图直观查看阶段、并行状态、阻塞原因与关联单据的最小垂直闭环。参考规格 `.scratch/so-to-procurement-v2/spec.md` 及 ADR-0001、ADR-0002。

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] 通过 Docker Compose 可一键拉起简体中文 ERPNext（含 MariaDB、Redis、Scheduler、Worker 与 `epower_erp` 自定义应用），服务健康检查通过
- [ ] 配置 ERPNext 原生 9 个业务角色（销售跟单、研发工程、研发项目、工程文员、结构工程师、研发主管、计划员、开发采购、执行采购）与系统管理员，淘汰明文登录码，服务端权限确保非采购岗位与非管理员无法读取采购单价与采购订单金额字段
- [ ] 销售跟单可在 ERPNext 原生界面人工录入含多条成品明细行（客户、成品、数量、交期）的销售订单（SO）
- [ ] 提交销售订单（SO）时，后端自动为每条销售订单行（SO Line）创建 1:1 绑定的 `SO Line Tracker`，初始进入并行研发确认阶段（符方与样板确认均为待确认）
- [ ] 任意已登录业务岗位人员可在追踪视图查看各销售订单行（SO Line）的当前阶段、并行确认状态、阻塞原因、关联单据与流转历史
- [ ] 建立双层测试入口并全部通过：本地 Python 3.12 零容器可运行纯规则单元测试，容器内 `bench run-tests` 可验证真实单据提交、追踪记录自动生成与 RBAC 拦截

## Comments

### 2026-12-13 Implementation & Local Verification
- **Implemented:**
  - Docker Compose stack (`docker-compose.yml`), custom ERPNext v15 image (`docker/erpnext/Dockerfile`), and idempotent Chinese site bootstrap (`docker/erpnext/create-site.sh`).
  - `epower_erp` Frappe app (`apps/epower_erp/`) with `SO Line Tracker` / `SO Line Tracker History` DocTypes, `Sales Order` submit/cancel lifecycle hooks, 9-role + admin RBAC isolation (`Purchase Order` / buying `Item Price` `has_permission`, `permission_query_conditions`, and `permlevel=1` Property Setters), tracking APIs (`epower_erp.api.tracker`), `SO Line Tracking Overview` Script Report, and `离散制造协同` Workspace.
  - Pure-Python rules (`epower_erp.rules.rbac`, `epower_erp.rules.so_tracking`) with zero Frappe dependency and container integration tests (`test_so_line_tracker.py`).
  - Dual-layer test runners (`scripts/test.ps1`, `scripts/test.sh`).
- **Verified locally (no Docker Desktop installed on host):**
  - `powershell -ExecutionPolicy Bypass -File scripts/test.ps1 -Mode unit`: `pytest -v` (12/12 passed), `mypy apps/epower_erp/epower_erp tests/unit` (27 files, 0 issues), `ruff check apps/epower_erp tests` (all checks passed).
  - `bash -n docker/erpnext/create-site.sh` and `bash -n scripts/test.sh` (0 syntax errors, LF line endings verified).
- **Pending container runtime verification (run once Docker Desktop is installed):**
  1. `docker compose up -d --build`
  2. `powershell -ExecutionPolicy Bypass -File scripts/test.ps1 -Mode container` (runs `bench --site erp.localhost run-tests --app epower_erp`)
