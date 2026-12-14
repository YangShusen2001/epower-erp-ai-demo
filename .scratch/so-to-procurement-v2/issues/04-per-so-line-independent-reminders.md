# 04: 单单独立 30 分钟计时催办、超时升级与 SMTP/企微投递

**What to build:** 在 Frappe 原生调度器中落地按「销售订单行（SO Line）× 当前活跃待办节点」各自独立计时的 30 分钟催办与 240 分钟超时升级（Escalation）机制：节点流转或退回即归零重计，每分钟巡检到期项并按单单独向责任人投递 SMTP 邮件或企业微信群机器人消息（不跨单合并），内置全局外发总开关、工作时段静音、演示短间隔配置与完整审计留痕。参考 ADR-0003。

**Blocked by:** 03: 原生库存净缺口 PR 转化、单价录入硬卡控与按供应商拆单提交 PO

**Status:** ready-for-agent

- [x] `SO Line Tracker` 每次进入新待办节点、被退回/驳回重派或办结时，事务内自动关闭旧 `SO Reminder Timer` 并按当前时刻为新活跃节点建立独立计时器（默认间隔 30 分钟，配置项支持演示调短至 1~2 分钟）
- [x] Frappe 原生 Scheduler 每分钟扫描到期且活跃的计时器，发送前二次复核对应任务是否仍未办结，严格按单单独发送，绝不跨销售订单合并，也不向已办结任务发送过时提醒
- [x] 支持管理员配置全局外发总开关（默认关闭，关闭时仅写入内部 `SO Reminder Log` 不执行外部投递）、可配置工作时段静音窗口（默认 09:00–18:30，演示可关闭）以及每岗位的 SMTP 收件邮箱与可选企业微信群机器人 Webhook
- [x] 单节点持续等待或阻塞满设定阈值（默认 240 分钟）时，自动向主管/管理员发送一次超时升级（Escalation）通知（同节点仅升级一次，驳回重派后重置），升级不改变任何业务审批结果
- [x] 抽象统一的 `NotificationChannel` 接口并提供 SMTP 适配器（纯文本 + 语义高亮 HTML 模板，不含敏感采购单价）与企业微信 Webhook 适配器（仅含单号、节点、期限与动作，单次投递防重发），所有成功/失败/重试与升级结果完整留痕于 `SO Reminder Log`
- [x] 使用确定性时钟 `now` 与内存 Recorder 适配器通过全部单测与集成测试（覆盖独立 SO 错峰计时、节点流转重置、工作时段静音、240 分钟升级、总开关保护与通道脱敏，零真实外发）

## Comments

### 2026-12-13 Implementation, Verification & Two-Axis Code Review
- **Implemented Modules**:
  - Pure rules & notification adapters: `apps/epower_erp/epower_erp/rules/reminders.py`, `apps/epower_erp/epower_erp/notifications/` (`base.py`, `smtp.py`, `wecom.py`, `recorder.py`).
  - DocTypes & defaults: `SO Reminder Role Route`, `SO Reminder Settings`, `SO Reminder Timer`, `SO Reminder Log`, plus `_ensure_reminder_defaults()` and RBAC setup in `apps/epower_erp/epower_erp/setup/install.py`.
  - Timer sync controller, minute-level scheduler & APIs: `apps/epower_erp/epower_erp/controllers/reminders.py`, `apps/epower_erp/epower_erp/api/reminders.py`, `apps/epower_erp/epower_erp/hooks.py` (`* * * * *` cron & `SO Line Tracker` `after_insert`/`on_update` hooks), and `so_line_tracker.js` (`查看催办记录` modal).
- **Two-Axis `/code-review` Fixes Applied**:
  - Fixed `bom_draft` `reset_token` stability across draft BOM creation (`controllers/bom.py` syncing timers + `STAGE_PENDING_BOM:<ts>` token) and added early `bom_review` timer tracking during pre-release R&D stages.
  - Prevented overnight `静音跳过` log flooding when an un-escalated timer reaches `>= 240m` outside work hours (`evaluate_timer_tick` checks `timer.next_remind_at >= defer_until`).
  - Deduplicated SMTP/WeCom channel dispatch loop, introduced typed `RoleRouteConfig` / `EscalationTargets` / `LoadedReminderSettings` dataclasses, shared `settings_doc_to_config`, removed unused `epower_skip_timer_sync` flag, and converted `ValueError` to `frappe.ValidationError` in `trigger_reminder_scan_now`.
- **Automated Verification (`.\scripts\test.ps1 -Mode all` after final edit)**:
  - `node --check apps/epower_erp/epower_erp/epower_erp/doctype/so_line_tracker/so_line_tracker.js`: passed.
  - `pytest -v`: **32/32 passed** (including `tests/unit/test_reminder_rules.py` and `tests/unit/test_frappe_metadata_and_compose.py`).
  - `mypy apps/epower_erp/epower_erp tests/unit`: **0 issues in 61 source files**.
  - `ruff check apps/epower_erp tests`: **All checks passed**.
  - Container `bench --site erp.localhost run-tests --app epower_erp`: **Ran 14 tests in 125.171s -> OK** (zero real outbound emails/HTTP, deterministic `now` & `InMemoryRecorderChannel`).

### 2026-12-13 独立审查修复与验收（待人工复核）

- 基线两条待采购请购行均无计时器。迁移按阶段进入时间补建缺失节点，复跑保留计时器编号与计时进度。已取消行不建新计时器。
- 放行前 BOM 驳回后，结构工程师的修订计时跟随修订版本。符方、样板与物料放行按各自的阶段变化，修订计时持续到重新送审。
- 手动与定时扫描在同一入口使用 MariaDB 行锁和 SKIP LOCKED。双连接测试中，竞争扫描从等待锁超时变为跳过已锁的计时器。此机制覆盖并发扫描，不保证外部服务接收后进程崩溃时恰好投递一次。
- 测试采用隔离网络与记录器，未向真实邮箱或企微发送。
- 最终双层验收通过。pytest 50/50，mypy 91 个文件无错误，ruff 通过，隔离 Frappe 21/21（175.254 秒）。
- erp.localhost 迁移后，00002-1 与 00003-1 各有一个 pr_generation 计时器，分别自 17:52:33、19:01:51 起算。再次补建后编号及起算时间不变。00004-1 已取消，无活跃计时器。调度器已恢复，外发开关为 0，邮件队列为 0。

### 2026-12-14 第二轮独立审查修复（待人工复核）

- 补建 BOM 审核计时器优先使用当前 BOM 版本的提交审核日志，缺失时查该版本送审历史。已有匹配计时器不重置。
- 旧版在两个渠道均失败时将升级成功数记为 1。新扫描结果分别返回 escalation_attempted 和 escalated。仅外部渠道有发送成功记录时标记升级完成，失败后下一轮可重试，成功后不重复升级。
- 模拟渠道覆盖失败、恢复和再次扫描。手动扫描测试显式关闭外发。
- 最终验收通过。pytest 56/56，mypy 95 个文件无错误，ruff 通过，独立 epreview1213 环境 Frappe 24/24（188.483 秒）。未使用演示数据库，未向真实邮箱或企微外发。
