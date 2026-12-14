"use client";

import { useState, type FormEvent } from "react";
import {
  extractErrorMessage,
  type ProviderConfigSummary,
  type RequestedProviderMode,
  type TrackerSummary,
  type TrackingAnalysisResponse,
} from "@/lib/types";

interface TrackingAgentPanelProps {
  providerMode: RequestedProviderMode;
  providerConfig: ProviderConfigSummary | null;
  trackers: TrackerSummary[];
  onSwitchToOllama: () => void;
}

const QUICK_QUESTIONS: string[] = [
  "明天需料最紧急的 3 笔订单是什么？",
  "哪些订单因为 BOM 驳回或资料退回卡住了？",
  "当前有哪些缺价无法执行采购的订单？",
];

export function TrackingAgentPanel({
  providerMode,
  providerConfig,
  trackers,
  onSwitchToOllama,
}: TrackingAgentPanelProps) {
  const [question, setQuestion] = useState("明天需料最紧急的 3 笔订单是什么？");
  const [selectedTracker, setSelectedTracker] = useState("");
  const [includeDraft, setIncludeDraft] = useState(true);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [copiedIndex, setCopiedIndex] = useState<number | null>(null);
  const [result, setResult] = useState<TrackingAnalysisResponse | null>(null);

  const effectiveLocal =
    providerMode === "ollama" ||
    (providerMode === "default" && Boolean(providerConfig?.active_is_local));

  const modelLabel = effectiveLocal
    ? providerConfig?.providers.ollama.model || "本机离线 AI"
    : `${providerConfig?.providers.openai_compatible.provider || "云端模型"} (${
        providerConfig?.providers.openai_compatible.model || "已配置模型"
      })`;

  const runQueueQuery = async (customQuestion?: string) => {
    const q = (customQuestion ?? question).trim();
    if (!q) return;
    setLoading(true);
    setErrorMsg("");
    setCopiedIndex(null);
    try {
      const resp = await fetch("/api/ai/api/v1/tracking/query", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question: q,
          include_reminder_draft: includeDraft,
          provider_mode: providerMode,
          top_k: 3,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        setErrorMsg(extractErrorMessage(data, resp.status));
        return;
      }
      setResult(data as TrackingAnalysisResponse);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "智能跟单查询失败");
    } finally {
      setLoading(false);
    }
  };

  const runSingleOrderDiagnose = async () => {
    const target = selectedTracker || trackers[0]?.name || "";
    if (!target) {
      setErrorMsg("当前 ERP 中暂无可诊断的销售订单行（SO Line）");
      return;
    }
    setLoading(true);
    setErrorMsg("");
    setCopiedIndex(null);
    try {
      const resp = await fetch(
        `/api/ai/api/v1/tracking/diagnose/${encodeURIComponent(target)}`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            question:
              question.trim() ||
              "请深度诊断该销售订单行的当前阻塞根因、历史退回/驳回情况、净缺口/缺价及催办状态，并起草可复制中文催办文案。",
            include_reminder_draft: includeDraft,
            provider_mode: providerMode,
            top_k: 3,
          }),
        },
      );
      const data = await resp.json();
      if (!resp.ok) {
        setErrorMsg(extractErrorMessage(data, resp.status));
        return;
      }
      setResult(data as TrackingAnalysisResponse);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "单单深度诊断失败");
    } finally {
      setLoading(false);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void runQueueQuery();
  };

  const handleCopyDraft = async (idx: number, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedIndex(idx);
    } catch {
      setCopiedIndex(idx);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className={`privacy-banner ${effectiveLocal ? "local" : ""}`} role="note">
        <div>
          <strong>{effectiveLocal ? "本机离线智能跟单：" : "分级隐私脱敏已启用："}</strong>
          {effectiveLocal
            ? `智能跟单与单单诊断仅在本机 AI（${modelLabel}）中运行，同时对 ERP 实时事实进行二次核验。`
            : `智能跟单向外部模型（${modelLabel}）仅发送脱敏临时编号（如 ITEM-001）、节点标签、等待分钟数与距交期天数；客户名称、真实单号、人员邮箱及采购单价绝不外发。`}
        </div>
        {!effectiveLocal && (
          <button type="button" className="btn" onClick={onSwitchToOllama}>
            一键切换本机离线 AI
          </button>
        )}
      </div>

      <section className="card">
        <h2 className="card-title">多工具只读智能跟单与单单深度诊断</h2>
        <form onSubmit={handleSubmit}>
          <div className="field-group">
            <label className="field-label" htmlFor="tracking-question-input">
              自然语言跟单提问（严格只读，绝不自动修改 ERP 数据或自动外发催办）
            </label>
            <div className="row-actions">
              <input
                id="tracking-question-input"
                className="input"
                style={{ flex: 1, minWidth: 260 }}
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="例如：SO-0003 为什么还没采购？或：明天需料最紧急的 3 笔订单是什么？"
              />
              <button
                type="submit"
                className="btn btn-primary"
                disabled={loading || !question.trim()}
              >
                {loading ? "多工具诊断中..." : "发起智能跟单分析"}
              </button>
            </div>
          </div>
        </form>

        <div className="row-actions" style={{ marginBottom: 12 }}>
          <span className="muted">快捷问题：</span>
          {QUICK_QUESTIONS.map((q) => (
            <button
              key={q}
              type="button"
              className="btn"
              disabled={loading}
              onClick={() => {
                setQuestion(q);
                void runQueueQuery(q);
              }}
            >
              {q}
            </button>
          ))}
        </div>

        <div
          className="row-actions"
          style={{
            paddingTop: 12,
            borderTop: "1px solid var(--border)",
            justifyContent: "space-between",
          }}
        >
          <div className="row-actions" style={{ flex: 1 }}>
            <label className="field-label" htmlFor="single-tracker-select">
              单单深度诊断：
            </label>
            <select
              id="single-tracker-select"
              className="select"
              style={{ maxWidth: 420 }}
              value={selectedTracker || trackers[0]?.name || ""}
              onChange={(e) => setSelectedTracker(e.target.value)}
            >
              {trackers.length === 0 ? (
                <option value="">暂无可诊断销售订单行</option>
              ) : (
                trackers.map((t) => (
                  <option key={t.name} value={t.name}>
                    {t.sales_order} / {t.name} · {t.item_name}（{t.current_stage}）
                  </option>
                ))
              )}
            </select>
            <button
              type="button"
              className="btn btn-confirm"
              disabled={loading || trackers.length === 0}
              onClick={() => void runSingleOrderDiagnose()}
            >
              单单深度诊断
            </button>
          </div>

          <label className="row-actions" style={{ fontSize: 13, cursor: "pointer" }}>
            <input
              type="checkbox"
              checked={includeDraft}
              onChange={(e) => setIncludeDraft(e.target.checked)}
            />
            生成可复制中文催办草稿
          </label>
        </div>

        {errorMsg && <div className="alert alert-error">{errorMsg}</div>}
      </section>

      {result && (
        <>
          {result.meta.fallback_used && (
            <div className="alert alert-warning" role="status">
              <span className="badge badge-warn" style={{ marginRight: 8 }}>
                {result.meta.fallback_badge || "已回退规则"}
              </span>
              <strong>{result.meta.fallback_reason || "模型不可用或未通过校验，已切换确定性规则。"}</strong>
            </div>
          )}

          {/* 1. ERP 系统事实 */}
          <section className="card">
            <div className="row-actions" style={{ justifyContent: "space-between", marginBottom: 8 }}>
              <h3 className="card-title" style={{ margin: 0 }}>
                1. ERP 系统事实（实时回查核验 · 不含采购单价）
              </h3>
              <span className="badge badge-ok">
                已核验 {result.erp_facts.length} 条记录 · 分级脱敏已保护
              </span>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>销售订单 / 行追踪</th>
                    <th>成品</th>
                    <th>当前阶段与责任岗位</th>
                    <th>等待 / 距交期</th>
                    <th>研发与 BOM / 缺价状态</th>
                    <th>阻塞原因与催办</th>
                  </tr>
                </thead>
                <tbody>
                  {result.erp_facts.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="muted">
                        暂无匹配订单行事实
                      </td>
                    </tr>
                  ) : (
                    result.erp_facts.map((fact) => (
                      <tr key={fact.tracker_name}>
                        <td>
                          <strong>{fact.sales_order}</strong>
                          <div className="muted">
                            {fact.tracker_name} · {fact.customer}
                          </div>
                        </td>
                        <td>
                          <div>{fact.item_name}</div>
                          <div className="muted">
                            {fact.item_code} · {fact.qty} {fact.uom}
                          </div>
                        </td>
                        <td>
                          <span className="badge">{fact.current_stage}</span>
                          <div className="muted">{fact.current_owner_roles || "-"}</div>
                        </td>
                        <td>
                          <div>已等 {fact.waiting_minutes} 分钟</div>
                          <div className="muted">
                            距需用日{" "}
                            {fact.days_to_required_date !== null
                              ? `${fact.days_to_required_date} 天`
                              : "-"}
                            （交期 {fact.delivery_date || "-"}）
                          </div>
                        </td>
                        <td>
                          <div>
                            符方:{fact.spec_confirm_status || "-"} / 样板:
                            {fact.sample_confirm_status || "-"} / 放行:
                            {fact.material_release_status || "-"}
                          </div>
                          <div className="muted">
                            BOM:{fact.bom_review_status || "-"}（驳回 {fact.bom_reject_count} 次） ·
                            录价:{fact.pricing_status || "-"}
                            {fact.missing_price_count > 0
                              ? `（缺价 ${fact.missing_price_count} 项）`
                              : ""}
                          </div>
                        </td>
                        <td>
                          <div>{fact.blocking_reason || "正常流转中"}</div>
                          <div className="muted">
                            已催 {fact.remind_count} 次
                            {fact.is_escalated && (
                              <span className="badge badge-danger" style={{ marginLeft: 6 }}>
                                已超时升级
                              </span>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </section>

          {/* 2. AI 根因分析与 RAG 知识引用 */}
          <section className="card">
            <div className="row-actions" style={{ justifyContent: "space-between", marginBottom: 8 }}>
              <h3 className="card-title" style={{ margin: 0 }}>
                2. AI 根因分析与工程知识库（RAG）引用
              </h3>
              <span className={`badge ${result.meta.fallback_used ? "badge-warn" : "badge-cloud"}`}>
                {result.meta.fallback_used
                  ? result.meta.fallback_badge || "已回退规则"
                  : `${result.meta.provider} / ${result.meta.model}`}
              </span>
            </div>

            <p style={{ marginTop: 0, fontWeight: 500 }}>{result.ai_analysis.summary}</p>

            <div className="grid-2">
              <div>
                <h4 style={{ margin: "0 0 8px", fontSize: 14 }}>优先跟进建议</h4>
                {result.ai_analysis.recommended_items.length === 0 ? (
                  <p className="muted">当前无待优先跟进项。</p>
                ) : (
                  result.ai_analysis.recommended_items.map((item) => (
                    <div key={item.tracker_name} className="citation-card">
                      <div className="citation-head">
                        <span>
                          #{item.priority_rank} {item.sales_order} / {item.item_name}
                        </span>
                        <span className="badge badge-ok">{item.current_stage}</span>
                      </div>
                      <div style={{ fontSize: 13 }}>
                        <div>
                          <strong>根因：</strong>
                          {item.root_cause}
                        </div>
                        <div style={{ marginTop: 4 }}>
                          <strong>建议动作：</strong>
                          {item.recommended_action}
                        </div>
                        {item.rag_source_ids.length > 0 && (
                          <div className="muted" style={{ marginTop: 4 }}>
                            引用知识片段：{item.rag_source_ids.join("、")}
                          </div>
                        )}
                      </div>
                    </div>
                  ))
                )}
              </div>

              <div>
                <h4 style={{ margin: "0 0 8px", fontSize: 14 }}>暂缓 / 不优先处理项（否定句隔离）</h4>
                {result.ai_analysis.deferred_items.length === 0 ? (
                  <p className="muted">暂无暂缓项。</p>
                ) : (
                  result.ai_analysis.deferred_items.map((item) => (
                    <div key={item.tracker_name} className="citation-card">
                      <div className="citation-head">
                        <span>
                          {item.sales_order} / {item.item_name}
                        </span>
                        <span className="badge">{item.current_stage}</span>
                      </div>
                      <div className="muted">{item.defer_reason}</div>
                    </div>
                  ))
                )}

                <h4 style={{ margin: "14px 0 8px", fontSize: 14 }}>
                  RAG 工程知识引用（{result.ai_analysis.rag_citations.length} 条）
                </h4>
                {result.ai_analysis.rag_citations.length === 0 ? (
                  <p className="muted">本次分析未命中或无需调用工程知识库。</p>
                ) : (
                  result.ai_analysis.rag_citations.map((hit) => (
                    <div key={hit.source_id} className="citation-card">
                      <div className="citation-head">
                        <span>
                          [{hit.source_id}] {hit.title}
                        </span>
                        <span className="badge">
                          {hit.category} · 得分 {hit.score.toFixed(3)}
                        </span>
                      </div>
                      <div style={{ fontSize: 12, whiteSpace: "pre-wrap" }}>{hit.snippet}</div>
                    </div>
                  ))
                )}
              </div>
            </div>
          </section>

          {/* 3. 可复制个性化中文催办草稿 */}
          <section className="card">
            <div className="row-actions" style={{ justifyContent: "space-between", marginBottom: 8 }}>
              <h3 className="card-title" style={{ margin: 0 }}>
                3. 可复制个性化中文催办草稿
              </h3>
              <span className="badge badge-warn">仅供人工复制或核对 · 绝不代替系统自动外发</span>
            </div>
            {result.reminder_drafts.length === 0 ? (
              <p className="muted">当前无需生成的催办草稿。</p>
            ) : (
              result.reminder_drafts.map((draft, idx) => (
                <div key={`${draft.tracker_name}-${idx}`} className="citation-card">
                  <div className="citation-head">
                    <span>
                      {draft.subject}（目标岗位：{draft.target_role}）
                    </span>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => void handleCopyDraft(idx, `${draft.subject}\n${draft.message}`)}
                    >
                      {copiedIndex === idx ? "已复制文案" : "复制催办文案"}
                    </button>
                  </div>
                  <div style={{ fontSize: 13, whiteSpace: "pre-wrap" }}>{draft.message}</div>
                  <div className="muted" style={{ marginTop: 6 }}>
                    {draft.disclaimer}
                  </div>
                </div>
              ))
            )}
          </section>

          {/* 4. 可展开只读工具调用轨迹 */}
          <section className="card">
            <details>
              <summary style={{ cursor: "pointer", fontWeight: 700, fontSize: 15 }}>
                4. 只读工具调用轨迹（共 {result.meta.rounds_used} 轮 ·{" "}
                {result.meta.tool_calls_count} 次工具调用 · 总耗时 {result.meta.latency_ms} ms）
              </summary>
              <div className="table-wrap" style={{ marginTop: 12 }}>
                <table>
                  <thead>
                    <tr>
                      <th>轮次</th>
                      <th>只读工具名称</th>
                      <th>脱敏参数摘要</th>
                      <th>状态</th>
                      <th>耗时</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.tool_traces.length === 0 ? (
                      <tr>
                        <td colSpan={5} className="muted">
                          本次请求直接由队列摘要或确定性规则生成，未触发多轮工具调用。
                        </td>
                      </tr>
                    ) : (
                      result.tool_traces.map((trace, idx) => (
                        <tr key={`${trace.tool_name}-${idx}`}>
                          <td>第 {trace.round_index} 轮</td>
                          <td>
                            <code>{trace.tool_name}</code>
                          </td>
                          <td>
                            <code>{trace.arguments_summary}</code>
                          </td>
                          <td>
                            <span className={`badge ${trace.ok ? "badge-ok" : "badge-danger"}`}>
                              {trace.ok ? "成功" : trace.error || "失败"}
                            </span>
                          </td>
                          <td>{trace.latency_ms} ms</td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </details>
          </section>
        </>
      )}
    </div>
  );
}
