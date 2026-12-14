# 离散制造 SO 到采购协同 ERP 系统与 AI 智能跟单驾驶舱

基于 **Frappe / ERPNext（单一数据库真相源）** 与 **独立 AI 转化与跟单驾驶舱（FastAPI + Next.js）** 构建的离散制造企业协同系统，覆盖从销售订单（SO）录入、并行研发确认（符方 & 样板确认）、物料放行、物料清单（BOM）硬卡控与驳回重审、库存净缺口请购（PR）、采购单价卡控、按供应商拆单提交采购订单（PO）到单单独立 30 分钟催办与超时升级的完整闭环。

---

## 核心业务闭环与工程亮点

```mermaid
flowchart LR
  User["业务员 / 工程师 / 采购"] --> Cockpit["AI 智能录单与跟单驾驶舱 (Next.js :3000)"]
  User --> ERP["ERPNext 工作台 (Frappe :8080)"]
  Cockpit -->|"文本/表格转草案 & 人工确认回写"| AIService["AI 旁路服务 (FastAPI :8100)"]
  Cockpit -->|"只读跨单诊断 / 单单追踪"| AIService
  AIService -->|"本地向量/知识检索"| RAG["工程知识库 (RAG)"]
  AIService -->|"脱敏后调用 / 超时自动回退规则"| LLM["OpenAI 兼容大模型 / 本地 Ollama"]
  AIService -->|"REST API（单一真相源）"| ERP
  ERP -->|"定时扫描与独立计时"| Scheduler["单单 30 分钟催办 / 240 分钟升级"]
```

- **9 角色 RBAC 权限隔离与 SO Line 粒度追踪**：围绕销售跟单、研发工程、研发项目、工程文员、结构工程师、研发主管、计划员、开发采购、执行采购建立权限边界；跨部门流转以单条销售订单行（`SO Line Tracker`）为独立追踪粒度，互不阻塞。
- **并行研发确认与双重硬卡控**：
  - 研发工程（符方）与研发项目（样板确认）并行开展，工程文员执行物料放行；
  - **BOM 硬卡控**：仅当符方、样板确认、物料放行均完成时才允许审核通过 BOM，并支持研发主管驳回与多版本修订重审闭环；
  - **采购单价硬卡控**：请购单（PR）转采购订单（PO）前校验有效采购单价与供应商，按供应商自动拆单提交 PO。
- **实时净缺口核算**：基于已审 BOM 计算毛需求，扣除当前可用库存与在途专单供应，生成真实净缺口请购单（PR）。
- **单单独立计时催办与升级**：基于 Frappe 调度器为每张订单待办节点独立计时，默认每 30 分钟催办（避开非工作时间，支持超时 240 分钟升级预警；出站通知默认安全关闭）。
- **AI 智能录单 + 严格只读跟单诊断**：
  - **3 类非结构化单据转化**：客户需求文本/表格转 SO 草案、结合本地工程知识库（RAG）生成 BOM 草案、供应商微信/邮件报价转采购核价草案；**所有写入均须人工确认后落库**，受 ERP 状态机约束。
  - **6 个严格只读业务工具跨单诊断**：通过 `GET /api/v1/tracking/tools` 暴露活跃追踪队列、SO Line 详情、工作流与退回历史、BOM 版本差异、净缺口与缺价状态、单单催办记录。
  - **分级隐私脱敏与确定性规则回退**：仅向外部模型发送脱敏临时编号（`ITEM-xxx`）、节点标签与等待时长；输出经强 Schema JSON 校验并回查 ERP 实时事实核验；**未配置大模型、超时或返回非法 JSON 时自动回退确定性规则并标注“已回退规则”**；催办草稿仅支持复制核对（`auto_send_allowed: false`）。

---

## 3 步快速启动（Docker Compose）

前置依赖：**Docker Desktop（Windows 需启用 WSL 2 后端）** 或 Linux/macOS Docker Compose。

> **免 API Key 即可完整体验**：不填写 `LLM_API_KEY` 也能正常启动全栈服务并完成全部演示与离线评测——AI 驾驶舱会自动启用确定性规则回退并在界面标注「已回退规则」。

### 第 1 步：准备环境变量

在项目根目录复制 `.env.example` 为 `.env`（切勿将包含真实密钥的 `.env` 提交到版本库）：

```powershell
# Windows PowerShell
Copy-Item .env.example .env
```

```bash
# macOS / Linux / Git Bash
cp .env.example .env
```

- 如需使用真实大模型（DeepSeek / OpenAI 兼容接口）或本地 Ollama，可在 `.env` 中补充 `LLM_API_KEY` 等字段；
- 在 Git Bash / macOS / Linux 下也可运行交互式向导：`bash scripts/setup-wizard.sh`。

### 第 2 步：启动全栈服务

```bash
docker compose up -d --build
```

首次启动会自动初始化 MariaDB、Redis、ERPNext 站点（默认 `erp.localhost`）并安装自定义业务应用 `epower_erp`。

### 第 3 步：注入演示数据与账号

等待容器健康检查通过后执行一键 Seed（幂等执行，可重复运行）：

```powershell
# Windows PowerShell
.\scripts\seed-demo.ps1
```

```bash
# macOS / Linux
./scripts/seed-demo.sh
```

启动完成后访问：
- **AI 智能录单与跟单驾驶舱**：`http://localhost:3000`
- **ERPNext 原生协同工作台**：`http://localhost:8080`（管理员账号 `Administrator`，默认密码见 `.env` 中 `ERPNEXT_ADMIN_PASSWORD`）

> **可选：开启 AI 驾驶舱与 ERPNext 实时联动**
> 如需在 `http://localhost:3000` 中直连 ERPNext 实时单据与回写草案，登录 ERPNext 后为管理员或 API 用户生成 API Key / Secret，填入 `.env` 的 `ERPNEXT_API_KEY` 与 `ERPNEXT_API_SECRET`，然后重启 AI 服务：
> `docker compose up -d ai-service`

---

## 演示账号与测试场景速查

执行 `seed-demo` 后将自动创建 **9 个 RBAC 角色账号**（默认密码 `EpowerDemo!2026`，可通过 `DEMO_USER_PASSWORD` 覆盖）、标准五金主数据、4 篇 RAG 知识库文档与 **5 笔典型业务场景订单**：

### 9 个角色演示账号

| 业务角色 | 登录邮箱 | 职责节点 |
| --- | --- | --- |
| 销售跟单 | `sales@epower.local` | 录入与提交销售订单（SO） |
| 研发工程 | `rd.spec@epower.local` | 并行节点：符方（规格确认） |
| 研发项目 | `rd.sample@epower.local` | 并行节点：样板确认 |
| 工程文员 | `doc.clerk@epower.local` | 物料放行与工程资料归档 |
| 结构工程师 | `struct.eng@epower.local` | 起草与修订物料清单（BOM） |
| 研发主管 | `rd.lead@epower.local` | BOM 审核通过 / 驳回 |
| 计划员 | `planner@epower.local` | 核算净缺口并生成采购请购单（PR） |
| 开发采购 | `sourcing@epower.local` | 核定供应商与采购单价录入 |
| 执行采购 | `buyer@epower.local` | 按供应商拆单提交采购订单（PO） |

### 5 笔预设演示订单（`DEMO-SEED-01` ~ `DEMO-SEED-05`）

| 场景编号 | 成品料号 | 当前演示状态与覆盖卡控 |
| --- | --- | --- |
| `DEMO-SEED-01` | `FG-LOCK-01` | **正常完成闭环**：符方 + 样板 + 放行 + BOM 审核 + PR 净缺口 + 双供应商录价 + 拆单提交 PO |
| `DEMO-SEED-02` | `FG-HINGE-02` | **并行等待场景**：符方已通过、样板待确认，预建草稿 BOM 供硬卡控演示 |
| `DEMO-SEED-03` | `FG-BRKT-03` | **BOM 驳回重审**：初版漏配防松螺母被研发主管驳回，已生成 v2 修订草稿 |
| `DEMO-SEED-04` | `FG-LATCH-04` | **缺价卡控场景**：PR 已生成，部分原料缺有效单价与供应商，阻止转 PO |
| `DEMO-SEED-05` | `FG-RAIL-05` | **明天需料紧急 + 超时升级**：需用日为明天且部分缺价卡控，回拨计时 260 分钟触发升级留痕 |

---

## 测试、离线 AI Eval 与全栈 E2E

```powershell
# 1) 本地零容器单元测试 + mypy + ruff
.\scripts\test.ps1 -Mode unit

# 2) 零费用离线 AI Eval 基准测试（无需外部大模型 Key）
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

---

## 架构文档索引

- 领域统一词表：[CONTEXT.md](CONTEXT.md)
- Phase 1 规格说明书：[.scratch/so-to-procurement-v2/spec.md](.scratch/so-to-procurement-v2/spec.md)
- 架构决策记录（ADR）：
  - [0001: 采用 Frappe / ERPNext 作为底层 ERP 内核](docs/adr/0001-erpnext-frappe-as-erp-core.md)
  - [0002: 采用“ERP 原生工作台 + 独立 AI 驾驶舱/旁路服务”混合架构](docs/adr/0002-hybrid-ui-and-ai-sidecar.md)
  - [0003: 采用基于 Frappe 调度器的单单独立计时催办机制](docs/adr/0003-per-so-line-independent-reminders.md)
  - [0004: AI 服务技术栈、可插拔扩展接口与 RAG/Tool Calling 边界](docs/adr/0004-ai-service-stack-and-rag-boundary.md)
