# 离散制造 SO 到采购协同与 AI 转化系统（ERP v2 — Phase 1）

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
