# 05: 独立 AI 服务（FastAPI）+ 驾驶舱、工程知识库（RAG）与三大非结构化单据转化

**What to build:** 搭建独立的 Python FastAPI + Pydantic AI 旁路服务与简体中文 React / Next.js AI 驾驶舱（纳入 Docker Compose 编排），建立四大可插拔接口（`LLMProvider`、`ERPAdapter`、`ToolRegistry`、`KnowledgeRetriever`），落地本地轻量嵌入式 RAG 工程知识库管理与检索，并打通三大非结构化单据转化草案（客户文本/表格 → SO 草案、工艺描述 + 工程知识库 RAG → 带引用来源的 BOM 草案、供应商报价文本/表格 → 含历史价偏差提示的单价录入草案），经人工确认后通过 ERPNext API 落库。参考 ADR-0002、ADR-0004。

**Blocked by:** 03: 原生库存净缺口 PR 转化、单价录入硬卡控与按供应商拆单提交 PO

**Status:** ready-for-agent

- [ ] 搭建 FastAPI AI 服务与 Next.js 中文驾驶舱并通过 Docker Compose 接入同一网络，服务内定义干净的可插拔 `LLMProvider`（支持 DeepSeek / Gemini / OpenAI / 本地 Ollama 通过环境变量一键切换）、`ERPAdapter`、`ToolRegistry` 与 `KnowledgeRetriever` 接口，不引入 LangChain / LangGraph
- [ ] 落地本地轻量嵌入式 RAG（`KnowledgeRetriever`），支持在驾驶舱导入、列出与测试检索非结构化工程知识库文档（工程 SOP、历史相似成品 BOM 案例、常见驳回经验），返回带来源标识的命中片段
- [ ] 打通「非结构化 → 销售订单（SO）草案」转化：支持粘贴客户邮件/聊天文本或上传 `.txt`/`.csv`/`.xlsx` 文件，输出 Pydantic 强校验的结构化草案及缺失字段提示，人工核对修改并点击确认后经 `ERPAdapter` 在 ERPNext 创建正式 SO
- [ ] 打通「工艺描述/待建 BOM 的 SO Line + 工程知识库 RAG → 物料清单（BOM）草案」转化：展示 RAG 引用的相似案例与工程规范依据，人工审查增删并确认后回写 ERPNext 草稿 BOM
- [ ] 打通「供应商报价文本/表格（`.txt`/`.csv`/`.xlsx`）→ 单价录入草案」转化：自动匹配采购请购单（PR）缺口物料并标出与历史采购价的明显偏差，人工确认后写入 ERPNext 采购单价
- [ ] 所有转化界面强制展示隐私提示（提示原文将发送给所选模型并支持切换本地 Ollama），绝不跳过人工确认自动落库；脱敏记录 AI 调用审计指标（入口、模型、耗时、校验结果与回退标记，不保存原始敏感报价或提示词原文）
- [ ] 通过 FastAPI `TestClient`（注入 Fake `LLMProvider` 与内存 Fake `ERPAdapter`）零 Docker 跑通全部转化、RAG 检索、Schema 校验拦截与确认落库测试，并验证真实 `ERPAdapter` 写入时受 ERPNext 后端卡控约束
