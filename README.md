# 离散制造 SO 到采购协同 ERP 系统（Phase 1）

基于 **Frappe / ERPNext（单一数据库真相源）** 与 **独立 AI 转化与跟单驾驶舱（FastAPI + Next.js）** 构建的离散制造企业协同系统，覆盖从销售订单（SO）录入、并行研发确认（符方 & 样板确认）、物料放行、物料清单（BOM）硬卡控与驳回重审、原生库存净缺口请购（PR）、采购单价卡控、按供应商拆单提交采购订单（PO）到单单独立 30 分钟催办的完整闭环。

## 核心文档索引

- 工程协同规则：[AGENTS.md](AGENTS.md)
- 领域统一词表：[CONTEXT.md](CONTEXT.md)
- 架构决策记录（ADR）：
  - [0001: 采用 Frappe / ERPNext 作为底层 ERP 内核](docs/adr/0001-erpnext-frappe-as-erp-core.md)
  - [0002: 采用“ERP 原生工作台 + 独立 AI 驾驶舱/旁路服务”混合架构](docs/adr/0002-hybrid-ui-and-ai-sidecar.md)
  - [0003: 采用基于 Frappe 调度器的单单独立计时催办机制](docs/adr/0003-per-so-line-independent-reminders.md)
  - [0004: AI 服务技术栈、可插拔扩展接口与 RAG/Tool Calling 边界](docs/adr/0004-ai-service-stack-and-rag-boundary.md)
- Phase 1 规格说明书：[.scratch/so-to-procurement-v2/spec.md](.scratch/so-to-procurement-v2/spec.md)

## 首次本机环境配置

本机需启用 **Docker Desktop（WSL 2 后端）** 并配置 `.env` 环境变量（以 [`.env.example`](.env.example) 为模板，切勿提交 `.env`）。

在 Windows PowerShell 中执行以下命令运行交互式配置向导：

```powershell
& "D:\Applications\Git\bin\bash.exe" scripts/setup-wizard.sh
```

向导将分 4 步引导你安装/验证 Docker Desktop，并安全写入 ERPNext 站点、大模型 API 与可选通知通道配置到 `.env`。

## 分阶段实现路线（在新会话按序执行 `/implement`）

每张任务单互相独立、边界自包含，建议每开一个新会话实现一张单：

1. **Ticket 01（无前置依赖）**：[01-erpnext-base-rbac-and-so-tracking.md](.scratch/so-to-procurement-v2/issues/01-erpnext-base-rbac-and-so-tracking.md)
2. **Ticket 02（Blocked by 01）**：[02-parallel-confirmations-release-and-bom-gate.md](.scratch/so-to-procurement-v2/issues/02-parallel-confirmations-release-and-bom-gate.md)
3. **Ticket 03（Blocked by 02）**：[03-net-shortage-pr-pricing-gate-and-po-split.md](.scratch/so-to-procurement-v2/issues/03-net-shortage-pr-pricing-gate-and-po-split.md)
4. **Ticket 04（Blocked by 03）**：[04-per-so-line-independent-reminders.md](.scratch/so-to-procurement-v2/issues/04-per-so-line-independent-reminders.md)
5. **Ticket 05（Blocked by 03，可与 04 并行）**：[05-ai-service-cockpit-rag-and-conversions.md](.scratch/so-to-procurement-v2/issues/05-ai-service-cockpit-rag-and-conversions.md)
6. **Ticket 06（Blocked by 04、05）**：[06-ai-tracking-agent-seed-eval-and-e2e.md](.scratch/so-to-procurement-v2/issues/06-ai-tracking-agent-seed-eval-and-e2e.md)

## 智能跟单驾驶舱、一键演示 Seed、AI Eval 与全栈 E2E

### 1. 智能跟单与单单诊断（AI 驾驶舱 & FastAPI）

- 驾驶舱地址：`http://localhost:3000`（标签页：**智能跟单与单单诊断**）；ERPNext 主系统：`http://localhost:8080`。
- AI 服务只读跟单端点：
  - `GET /api/v1/tracking/tools`：列出 6 个严格只读业务工具（活跃追踪队列、SO Line 详情、工作流与退回历史、BOM 版本差异、净缺口与缺价状态、单单催办记录）。
  - `POST /api/v1/tracking/query`：自然语言跨单跟单问答。
  - `POST /api/v1/tracking/diagnose/{tracker_name}`：单条销售订单行深度诊断。
- 分级隐私与安全兜底：仅向外部模型发送脱敏临时编号（`ITEM-xxx`）、节点标签、等待分钟数与距需用日/交期天数；输出经强 Schema JSON 校验并回查 ERP 实时事实核验；模型不可用、超时、返回非法 JSON 或越界单号时自动回退确定性规则并标注 **已回退规则**；催办草稿仅支持复制核对（`auto_send_allowed: false`）。

### 2. 一键开发 / 演示 Seed 命令

启动 Docker Compose 全栈后执行：

```powershell
.\scripts\seed-demo.ps1
```

或在 Linux / macOS / Git Bash 下执行 `./scripts/seed-demo.sh`。命令幂等初始化：
- 9 个真实 RBAC 测试账号（默认密码可通过环境变量 `DEMO_USER_PASSWORD` 覆盖，默认 `EpowerDemo!2026`）：
  - `sales@epower.local`（销售跟单）、`rd.spec@epower.local`（研发工程）、`rd.sample@epower.local`（研发项目）、`doc.clerk@epower.local`（工程文员）、`struct.eng@epower.local`（结构工程师）、`rd.lead@epower.local`（研发主管）、`planner@epower.local`（计划员）、`sourcing@epower.local`（开发采购）、`buyer@epower.local`（执行采购）
- 标准五金成品/原材料/客户/供应商主数据、期初库存与历史采购参考价
- 4 篇工程知识库（RAG）示例文档
- 5 笔覆盖正常流转闭环、并行等待、BOM 驳回重审、缺价卡控与明天需料紧急（超时升级）场景的演示销售订单（`DEMO-SEED-01` ~ `DEMO-SEED-05`）

### 3. 测试与 AI 评测（Eval & E2E）

```powershell
# 1) 本地零容器单元测试 + mypy + ruff
.\scripts\test.ps1 -Mode unit

# 2) 零费用离线 AI Eval 基准测试
$env:PYTHONPATH = "apps/ai_service"
python -m ai_service.eval_suite

# 3) 真实大模型 --live AI Eval 评测（读取 .env 配置）
python -m ai_service.eval_suite --live

# 4) 容器内 Frappe 集成测试
.\scripts\test.ps1 -Mode container

# 5) Docker Compose 全栈端到端 E2E 验收
$env:EPOWER_E2E_TEST = "1"
pytest tests/integration/test_full_stack_e2e.py -v
```
