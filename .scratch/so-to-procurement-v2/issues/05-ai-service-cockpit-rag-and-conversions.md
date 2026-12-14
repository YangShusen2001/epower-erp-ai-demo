# 05: 独立 AI 服务（FastAPI）+ 驾驶舱、工程知识库（RAG）与三大非结构化单据转化

**What to build:** 搭建独立的 Python FastAPI + Pydantic AI 旁路服务与简体中文 React / Next.js AI 驾驶舱（纳入 Docker Compose 编排），建立四大可插拔接口（`LLMProvider`、`ERPAdapter`、`ToolRegistry`、`KnowledgeRetriever`），落地本地轻量嵌入式 RAG 工程知识库管理与检索，并打通三大非结构化单据转化草案（客户文本/表格 → SO 草案、工艺描述 + 工程知识库 RAG → 带引用来源的 BOM 草案、供应商报价文本/表格 → 含历史价偏差提示的单价录入草案），经人工确认后通过 ERPNext API 落库。参考 ADR-0002、ADR-0004。

**Blocked by:** 03: 原生库存净缺口 PR 转化、单价录入硬卡控与按供应商拆单提交 PO

**Status:** ready-for-agent

- [x] 搭建 FastAPI AI 服务与 Next.js 中文驾驶舱并通过 Docker Compose 接入同一网络，服务内定义干净的可插拔 `LLMProvider`（支持 DeepSeek / Gemini / OpenAI / 本地 Ollama 通过环境变量一键切换）、`ERPAdapter`、`ToolRegistry` 与 `KnowledgeRetriever` 接口，不引入 LangChain / LangGraph
- [x] 落地本地轻量嵌入式 RAG（`KnowledgeRetriever`），支持在驾驶舱导入、列出与测试检索非结构化工程知识库文档（工程 SOP、历史相似成品 BOM 案例、常见驳回经验），返回带来源标识的命中片段
- [x] 打通「非结构化 → 销售订单（SO）草案」转化：支持粘贴客户邮件/聊天文本或上传 `.txt`/`.csv`/`.xlsx` 文件，输出 Pydantic 强校验的结构化草案及缺失字段提示，人工核对修改并点击确认后经 `ERPAdapter` 在 ERPNext 创建正式 SO
- [x] 打通「工艺描述/待建 BOM 的 SO Line + 工程知识库 RAG → 物料清单（BOM）草案」转化：展示 RAG 引用的相似案例与工程规范依据，人工审查增删并确认后回写 ERPNext 草稿 BOM
- [x] 打通「供应商报价文本/表格（`.txt`/`.csv`/`.xlsx`）→ 单价录入草案」转化：自动匹配采购请购单（PR）缺口物料并标出与历史采购价的明显偏差，人工确认后写入 ERPNext 采购单价
- [x] 所有转化界面强制展示隐私提示（提示原文将发送给所选模型并支持切换本地 Ollama），绝不跳过人工确认自动落库；脱敏记录 AI 调用审计指标（入口、模型、耗时、校验结果与回退标记，不保存原始敏感报价或提示词原文）
- [x] 通过 FastAPI `TestClient`（注入 Fake `LLMProvider` 与内存 Fake `ERPAdapter`）零 Docker 跑通全部转化、RAG 检索、Schema 校验拦截与确认落库测试，并验证真实 `ERPAdapter` 写入时受 ERPNext 后端卡控约束

## Comments

### 2026-12-13 Implementation & Verification
- **AI Sidecar Service (`apps/ai_service/`)**:
  - Implemented pluggable interfaces under `apps/ai_service/ai_service/interfaces/`: `LLMProvider` / `OpenAICompatibleLLMProvider` / `LLMProviderRouter` (`llm.py`), `ERPAdapter` / `ERPNextAdapter` (`erp.py`), `ToolRegistry` / `build_default_tool_registry` (`tools.py`), and `KnowledgeRetriever` / `SQLiteHybridKnowledgeRetriever` (`knowledge.py`, BM25 + TF-IDF cosine hybrid search over mixed CJK & hardware item-code tokens).
  - Implemented `.txt` / `.md` / `.csv` / `.xlsx` parsing (`services/file_parser.py`), sanitized JSONL AI call metrics logging (`services/audit.py`), strict Pydantic schemas (`schemas/`), `ConversionService` (`services/conversions.py`), deterministic test doubles (`fakes.py`), and FastAPI routers/app (`routers/`, `app.py`, `main.py`). Zero LangChain/LangGraph dependencies.
- **Simplified Chinese AI Cockpit (`apps/cockpit/`)**:
  - Built Next.js 15 App Router UI with `/api/health` and `/api/ai/[...path]` proxy routes, `CockpitShell`, mandatory `PrivacyBanner` (with 1-click switch to local Ollama), `SOConversionPanel`, `BOMConversionPanel` (side-by-side RAG citation cards), `PricingConversionPanel` (PR shortage matching & historical price deviation badges), and `KnowledgePanel` (knowledge import/search/delete + sanitized audit metrics).
- **Docker Compose & Tooling**:
  - Added `docker/ai-service/Dockerfile`, `docker/cockpit/Dockerfile`, `.dockerignore`, and wired `ai-service`, `cockpit`, and `ai-rag-data` volume into `docker-compose.yml`. Updated `pyproject.toml`, `scripts/test.ps1`, and `scripts/test.sh` (LF preserved).
- **Automated Verification (all run after final edit)**:
  - `.\scripts\test.ps1 -Mode unit`: **42/42 pytest tests passed**, `mypy` **0 issues in 86 source files**, `ruff` **All checks passed**.
  - `apps/cockpit`: `npx tsc --noEmit` and `npm run build` exited **0**.
  - `docker compose ps`: `backend`, `frontend`, `ai-service`, and `cockpit` all `healthy`; HTTP smoke checks passed (`http://127.0.0.1:8100/health`, `http://127.0.0.1:3000/api/health`, `http://127.0.0.1:3000/api/ai/api/v1/config/providers`, `http://127.0.0.1:3000/`, `http://127.0.0.1:8080/api/method/ping`).
  - `ERPNEXT_LIVE_TEST=1 pytest -v tests/integration/test_real_erp_adapter_gates.py`: **1/1 passed**, verifying real `ERPNextAdapter` SO submission + `SO Line Tracker` creation, draft BOM creation, unauthorized role `403` rejection, pre-R&D BOM approval gate rejection, and pre-PR pricing gate rejection.

### 2026-12-13 独立审查修复与验收（待人工复核）

- 缺币种确认原先返回 HTTP 200。当前确认模型、ERP 适配器、原生录价及 PO 校验均保留币种约束。采购币种取公司本位币，必须存在同币种的启用采购价目表，不自动换汇。
- 草案显示原币种和 ERP 目标币种，结构化报价优先保留表格币种，历史价仅在同币种之间比较。混合报价中的任一不匹配行会阻止整批写入。
- 浏览器使用本地 Next.js、FastAPI、模拟模型和内存 ERP。USD 与 CNY 混合报价显示警告，确认按钮禁用。重新输入 CNY 报价后人工确认，测试 PR 进入待执行采购。真实 Frappe 校验在独立测试库执行。
- HTTP 适配器请求体覆盖 EUR 币种传递。TypeScript、Next.js 生产构建与原生采购脚本语法检查通过。
- 最终双层验收通过。pytest 50/50，mypy 91 个文件无错误，ruff 通过，隔离 Frappe 21/21（175.254 秒）。
- 已部署 ERP、AI 服务及驾驶舱镜像，健康检查通过。未在现有业务站点录入测试价格。

### 2026-12-14 第二轮独立审查修复（待人工复核）

- 三类草案发放唯一 draft_id。服务端持久化草案目标、调用身份摘要、确认内容摘要与结果，ERP 在单据事务内按草案编号保存回执。同一草案重试返回原结果，修改已确认内容须重新生成草案。
- 新增 AI Confirmation Receipt DocType，后续部署需先迁移 ERP，并同步更新 AI 服务与驾驶舱。旧版无编号草案须重新生成。演示站点未执行本轮迁移。
- BOM 确认核对原追踪行和成品。报价复核追踪行、成品、PR、请购物料行及币种。测试覆盖并发、进程重建、已提交后响应丢失、BOM 写入与核价重放。
- 文本按物料所在报价段识别前置和后置币种，含 CAD、AUD、加元、澳元。原文冲突、缺失或只有模糊符号时禁止按人民币写入。
- 本机浏览器连接模拟模型及内存 ERP，验证三种确认成功后禁用按钮、BOM 异步返回期间切换目标、成品修改和报价目标切换清空旧草案、混币禁用及同币核价。Frappe 业务写入另在隔离数据库验证。
- 最终验收通过。pytest 56/56，mypy 95 个文件无错误，ruff 通过，独立 epreview1213 环境 Frappe 24/24（188.483 秒）。未使用演示数据库，未向真实邮箱或企微外发。
