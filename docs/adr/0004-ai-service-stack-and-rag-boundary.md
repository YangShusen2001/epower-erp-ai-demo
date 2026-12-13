# AI 服务技术栈、可插拔扩展接口与 RAG/Tool Calling 边界

Status: accepted

独立 AI 服务采用 Python FastAPI + Pydantic，搭配 React / Next.js 轻量 AI 驾驶舱前端；内部定义 `LLMProvider`、`ERPAdapter`、`ToolRegistry` 与 `KnowledgeRetriever` 四套可插拔抽象接口，不绑定 LangChain / LangGraph 等重型编排框架。实时业务数据（订单状态、库存、BOM 审批、价格与催办记录）严格通过 ERPNext REST API Tool Calling 获取并做数据库事实校验；RAG 专门用于检索非结构化工程知识库（工程 SOP、历史相似 BOM 案例、常见驳回经验），Phase 1 采用嵌入式本地混合/向量检索（如 Chroma / SQLite-vec）零额外重型容器落地，后续可通过 `KnowledgeRetriever` 无缝切换至 Qdrant 或 pgvector。

## Considered Options

- **纯 TypeScript（Next.js 全栈 + Vercel AI SDK）**：前后端同语言，但与 Python/Frappe 后端技术栈割裂，且团队/项目后续 AI 评测与数据处理脚本更偏 Python 生态。
- **Phase 1 不做 RAG，仅留空接口**：实现最简，但工程 SOP 与历史相似 BOM 案例无法在 Phase 1 真正产生可演示、可评测的转化辅助价值。
- **直接引入 LangChain / LangGraph + 独立 Qdrant 容器**：前期运维和框架耦合度过高，掩盖了对 Tool Calling、结构化校验与事实核验的直接掌控。

## Consequences

- 模型接入采用 OpenAI 兼容抽象，支持 DeepSeek / Gemini / OpenAI / 本地 Ollama 一键切换。
- 采用分级隐私策略：智能跟单分析保持匿名 ID 脱敏并回查 ERP 事实；非结构化单据转化（文本/CSV/XLSX）明确标注隐私提示并支持本地 Ollama，且输出仅为草案，必须经人工确认后再调 ERP API 落库。
- 配套离线与在线 AI 评测集（Eval），覆盖工具调用、结构化输出校验、RAG 引用准确度与模型失败回退规则。
