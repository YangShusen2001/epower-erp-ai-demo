"use client";

import { useRef, useState } from "react";
import {
  extractErrorMessage,
  type BOMConfirmResponse,
  type BOMConvertResponse,
  type BOMDraftLine,
  type RequestedProviderMode,
  type TrackerSummary,
} from "@/lib/types";

interface BOMConversionPanelProps {
  providerMode: RequestedProviderMode;
  trackers: TrackerSummary[];
  onWriteCompleted: () => void;
}

export function BOMConversionPanel({
  providerMode,
  trackers,
  onWriteCompleted,
}: BOMConversionPanelProps) {
  const [trackerName, setTrackerName] = useState("");
  const [finishedItemCode, setFinishedItemCode] = useState("");
  const [processDescription, setProcessDescription] = useState("");
  const [loadingDraft, setLoadingDraft] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState("");

  const [convertResult, setConvertResult] = useState<BOMConvertResponse | null>(null);
  const [items, setItems] = useState<BOMDraftLine[]>([]);
  const [confirmedResult, setConfirmedResult] = useState<BOMConfirmResponse | null>(null);

  function handleSelectTracker(nextTracker: string) {
    clearDraft();
    setTrackerName(nextTracker);
    const matched = trackers.find((t) => t.name === nextTracker);
    setFinishedItemCode(matched?.item_code ?? "");
  }

  const generation = useRef(0);

  function clearDraft() {
    generation.current++;
    setConvertResult(null);
    setItems([]);
    setConfirmedResult(null);
    setError("");
    setLoadingDraft(false);
    setConfirming(false);
  }

  async function handleGenerateDraft(e: React.FormEvent) {
    e.preventDefault();
    clearDraft();
    const version = generation.current;
    setError("");
    setConfirmedResult(null);
    setLoadingDraft(true);
    try {
      const resp = await fetch("/api/ai/api/v1/conversions/bom/draft", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tracker_name: trackerName.trim() || null,
          finished_item_code: finishedItemCode.trim(),
          process_description: processDescription,
          provider_mode: providerMode,
          top_k: 4,
          allow_fallback: true,
        }),
      });
      const payload = await resp.json();
      if (version !== generation.current) return;
      if (!resp.ok) {
        setError(extractErrorMessage(payload, resp.status));
        return;
      }
      const data = payload as BOMConvertResponse;
      setConvertResult(data);
      setItems(data.draft.items);
      if (data.draft.finished_item_code && !finishedItemCode) {
        setFinishedItemCode(data.draft.finished_item_code);
      }
    } catch (err) {
      if (version !== generation.current) return;
      setError(err instanceof Error ? err.message : "生成物料清单（BOM）草案失败");
    } finally {
      if (version === generation.current) setLoadingDraft(false);
    }
  }

  function updateItem(idx: number, patch: Partial<BOMDraftLine>) {
    setItems((prev) => prev.map((row, i) => (i === idx ? { ...row, ...patch } : row)));
  }

  function addRow() {
    setItems((prev) => [
      ...prev,
      {
        item_code: "",
        item_name: "",
        qty: 1,
        uom: "Nos",
        matched_in_erp: false,
        source_citation: "",
        rationale: "人工补充",
      },
    ]);
  }

  function removeRow(idx: number) {
    setItems((prev) => prev.filter((_, i) => i !== idx));
  }

  async function handleConfirmWrite() {
    if (!convertResult || confirmedResult || confirming) return;
    const version = generation.current;
    setError("");
    setConfirming(true);
    try {
      const resp = await fetch("/api/ai/api/v1/conversions/bom/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          draft_id: convertResult.draft.draft_id,
          tracker_name: convertResult.draft.tracker_name,
          finished_item_code: convertResult.draft.finished_item_code,
          items: items.map((row) => ({
            item_code: row.item_code,
            qty: Number(row.qty),
            uom: row.uom || null,
          })),
        }),
      });
      const payload = await resp.json();
      if (version !== generation.current) return;
      if (!resp.ok) {
        setError(extractErrorMessage(payload, resp.status));
        return;
      }
      setConfirmedResult(payload as BOMConfirmResponse);
      onWriteCompleted();
    } catch (err) {
      if (version !== generation.current) return;
      setError(err instanceof Error ? err.message : "回写 ERPNext 草稿 BOM 失败");
    } finally {
      if (version === generation.current) setConfirming(false);
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <section className="card">
        <h2 className="card-title">1. 工艺描述与待建 BOM 销售订单行选择</h2>
        <form onSubmit={handleGenerateDraft}>
          <div className="grid-2">
            <div className="field-group">
              <label className="field-label" htmlFor="bom-tracker-select">
                选择待建 BOM 的销售订单行（SO Line Tracker）
              </label>
              <select
                id="bom-tracker-select"
                className="select"
                value={trackerName}
                onChange={(e) => handleSelectTracker(e.target.value)}
              >
                <option value="">-- 不绑定或手动输入追踪 ID --</option>
                {trackers.map((t) => (
                  <option key={t.name} value={t.name}>
                    {t.name} | {t.sales_order} | {t.item_code} ({t.current_stage})
                  </option>
                ))}
              </select>
            </div>
            <div className="field-group">
              <label className="field-label" htmlFor="bom-tracker-input">
                追踪 ID / 成品编码
              </label>
              <div style={{ display: "flex", gap: 8 }}>
                <input
                  id="bom-tracker-input"
                  className="input"
                  placeholder="追踪 ID，如 TRK-0001"
                  value={trackerName}
                  onChange={(e) => handleSelectTracker(e.target.value)}
                />
                <input
                  className="input"
                  placeholder="成品编码，如 FG-LOCK-01"
                  value={finishedItemCode}
                  onChange={(e) => { clearDraft(); setFinishedItemCode(e.target.value); }}
                />
              </div>
            </div>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="bom-process-desc">
              成品工艺描述 / 客户技术要求
            </label>
            <textarea
              id="bom-process-desc"
              className="textarea"
              placeholder="例如：户外防水智能门锁外壳，采用304不锈钢冲压折弯，配M4防松螺丝及防潮垫片，需遵循盐雾防松工艺规范。"
              value={processDescription}
              onChange={(e) => setProcessDescription(e.target.value)}
            />
          </div>

          <div className="row-actions">
            <button
              type="submit"
              className="btn btn-primary"
              disabled={confirming || loadingDraft || !processDescription.trim()}
            >
              {loadingDraft ? "正在检索工程知识库并生成 BOM 草案..." : "结合工程知识库（RAG）生成 BOM 草案"}
            </button>
            <span className="muted">回写仅生成草稿 BOM，仍受研发主管审核与符方/样板硬卡控约束</span>
          </div>
        </form>

        {error && <div className="alert alert-error">{error}</div>}
      </section>

      {convertResult && (
        <div className="grid-2">
          <section className="card">
            <h2 className="card-title">2. 物料清单（BOM）草案审查与增删</h2>
            <div className="row-actions" style={{ marginBottom: 10 }}>
              <span className="badge">
                模型：{convertResult.meta.provider} / {convertResult.meta.model}（{convertResult.meta.latency_ms}ms）
              </span>
              {convertResult.meta.fallback_used && (
                <span className="badge badge-warn">已回退规则解析</span>
              )}
            </div>

            {convertResult.draft.engineering_notes && (
              <div className="alert alert-success" style={{ marginBottom: 10 }}>
                <strong>工程建议：</strong>
                {convertResult.draft.engineering_notes}
              </div>
            )}
            {convertResult.draft.warnings.length > 0 && (
              <div className="alert alert-warning">
                {convertResult.draft.warnings.join("；")}
              </div>
            )}

            <div className="table-wrap" style={{ marginTop: 10 }}>
              <table>
                <thead>
                  <tr>
                    <th>子物料编码</th>
                    <th>单耗数量</th>
                    <th>单位</th>
                    <th>引用来源</th>
                    <th>依据说明</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((row, idx) => (
                    <tr key={`${idx}-${row.item_code}`}>
                      <td>
                        <input
                          className="input"
                          value={row.item_code}
                          onChange={(e) => updateItem(idx, { item_code: e.target.value })}
                        />
                      </td>
                      <td>
                        <input
                          className="input"
                          type="number"
                          min="0.0001"
                          step="any"
                          value={row.qty}
                          onChange={(e) => updateItem(idx, { qty: Number(e.target.value) })}
                        />
                      </td>
                      <td>
                        <input
                          className="input"
                          value={row.uom}
                          onChange={(e) => updateItem(idx, { uom: e.target.value })}
                        />
                      </td>
                      <td>
                        {row.source_citation ? (
                          <span className="badge badge-cloud">{row.source_citation}</span>
                        ) : (
                          <span className="muted">无引用</span>
                        )}
                      </td>
                      <td>{row.rationale}</td>
                      <td>
                        <button type="button" className="btn btn-danger" onClick={() => removeRow(idx)}>
                          删除
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="row-actions" style={{ marginTop: 12, justifyContent: "space-between" }}>
              <button type="button" className="btn" onClick={addRow}>
                + 新增子物料
              </button>
              <button
                type="button"
                className="btn btn-confirm"
                disabled={confirming || !!confirmedResult || !trackerName.trim() || items.length === 0 ||
                  trackerName.trim() !== convertResult.draft.tracker_name ||
                  finishedItemCode.trim() !== convertResult.draft.finished_item_code}
                onClick={handleConfirmWrite}
              >
                {confirming ? "正在回写草稿 BOM..." : "人工审查确认，回写 ERPNext 草稿 BOM"}
              </button>
            </div>

            {confirmedResult && (
              <div className="alert alert-success">
                已创建 ERPNext 草稿 BOM：<strong>{confirmedResult.bom_name}</strong>（关联追踪行{" "}
                {confirmedResult.tracker}，版次 v{confirmedResult.revision_no}，状态：
                {confirmedResult.review_status}）。
              </div>
            )}
          </section>

          <section className="card">
            <h2 className="card-title">3. 工程知识库 RAG 命中引用片段（{convertResult.rag_citations.length} 条）</h2>
            {convertResult.rag_citations.length === 0 ? (
              <p className="muted">当前工程知识库暂无命中片段，请先在「工程知识库 & 审计」标签导入 SOP 或历史 BOM 案例。</p>
            ) : (
              convertResult.rag_citations.map((hit) => (
                <div key={hit.source_id} className="citation-card">
                  <div className="citation-head">
                    <span>
                      [{hit.source_id}] {hit.title}
                    </span>
                    <span className="badge">
                      {hit.category} · 相关度 {hit.score.toFixed(2)}
                    </span>
                  </div>
                  <div style={{ fontSize: 13, whiteSpace: "pre-wrap" }}>{hit.snippet}</div>
                  <div className="muted" style={{ marginTop: 6 }}>
                    来源：{hit.source_name}
                    {hit.tags.length > 0 ? ` ｜ 标签：${hit.tags.join("、")}` : ""}
                  </div>
                </div>
              ))
            )}
          </section>
        </div>
      )}
    </div>
  );
}
