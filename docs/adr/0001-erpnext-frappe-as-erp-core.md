# 采用 Frappe / ERPNext 作为底层 ERP 内核

Status: accepted

我们选择基于 Frappe / ERPNext 开源框架进行原生扩展，而不是从零自研 ERP 内核，也不沿用第一版的 Tryton 外挂 SQLite 模式。ERPNext 的原生单据模型（Sales Order、BOM、Material Request、Item Price / Supplier Quotation、Purchase Order）与本项目的离散制造 SO 到采购流程高度对齐，且自带权限体系、定时调度、邮件通知与后续仓储/生产/财务模块，能够以单一数据库真相源支撑从 Phase 1 MVP 演进到完整 ERP。

## Considered Options

- **现代全栈自研（FastAPI/Next.js + PostgreSQL）**：控制力最强，但后续扩展仓储、MRP、车间生产与财务需要重复造大量基础 ERP 轮子。
- **Odoo Community**：制造业生态强且支持 Windows 原生 PostgreSQL，但社区版缺少原生审批流/PLM 配套，轻量定制与现代 REST API 集成不如 Frappe 顺手。
- **Tryton 8.0 原生模块重写**：无外部容器依赖，但原生 UI 简陋且国内企业落地度与社区生态明显弱于 ERPNext 与 Odoo。

## Consequences

- 开发与部署依赖 Docker Compose（或 WSL2）运行 Frappe + MariaDB + Redis，不再支持 Windows 零依赖裸跑。
- 所有业务单据、状态机卡控与权限必须沉淀为 ERPNext 原生自定义 App，禁止另起业务数据库。
