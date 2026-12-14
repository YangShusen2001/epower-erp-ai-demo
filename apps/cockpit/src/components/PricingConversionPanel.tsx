"use client";

import { useRef, useState } from "react";
import {
  extractErrorMessage,
  type DeviationLevel,
  type PricingConfirmResponse,
  type PricingConvertResponse,
  type PricingDraftLine,
  type RequestedProviderMode,
  type TrackerSummary,
} from "@/lib/types";

interface PricingConversionPanelProps {
  providerMode: RequestedProviderMode;
  trackers: TrackerSummary[];
  onWriteCompleted: () => void;
}

function deviationBadgeClass(level: DeviationLevel): string {
  if (level === "high") return "badge badge-danger";
  if (level === "warning") return "badge badge-warn";
  if (level === "normal") return "badge badge-ok";
  return "badge";
}

export function PricingConversionPanel({
  providerMode,
  trackers,
  onWriteCompleted,
}: PricingConversionPanelProps) {
  const [trackerName, setTrackerName] = useState("");
  const [rawText, setRawText] = useState("");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [loadingDraft, setLoadingDraft] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState("");

  const [convertResult, setConvertResult] = useState<PricingConvertResponse | null>(null);
  const [items, setItems] = useState<PricingDraftLine[]>([]);
  const [confirmedResult, setConfirmedResult] = useState<PricingConfirmResponse | null>(null);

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
      const form = new FormData();
      form.append("tracker_name", trackerName);
      form.append("raw_text", rawText);
      form.append("provider_mode", providerMode);
      form.append("allow_fallback", "true");
      if (selectedFile) {
        form.append("file", selectedFile);
      }
      const resp = await fetch("/api/ai/api/v1/conversions/pricing/draft", {
        method: "POST",
        body: form,
      });
      const payload = await resp.json();
      if (version !== generation.current) return;
      if (!resp.ok) {
        setError(extractErrorMessage(payload, resp.status));
        return;
      }
      const data = payload as PricingConvertResponse;
      setConvertResult(data);
      setItems(data.draft.items);
    } catch (err) {
      if (version !== generation.current) return;
      setError(err instanceof Error ? err.message : "生成采购单价录入草案失败");
    } finally {
      if (version === generation.current) setLoadingDraft(false);
    }
  }

  function updateItem(idx: number, patch: Partial<PricingDraftLine>) {
    setItems((prev) => prev.map((row, i) => (i === idx ? { ...row, ...patch } : row)));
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
      const resp = await fetch("/api/ai/api/v1/conversions/pricing/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          draft_id: convertResult.draft.draft_id,
          tracker_name: convertResult.draft.tracker_name,
          items: items.map((row) => ({
            material_request_item: row.material_request_item || null,
            item_code: row.item_code,
            supplier: row.supplier,
            unit_price: Number(row.unit_price),
            currency: row.currency,
          })),
        }),
      });
      const payload = await resp.json();
      if (version !== generation.current) return;
      if (!resp.ok) {
        setError(extractErrorMessage(payload, resp.status));
        return;
      }
      setConfirmedResult(payload as PricingConfirmResponse);
      onWriteCompleted();
    } catch (err) {
      if (version !== generation.current) return;
      setError(err instanceof Error ? err.message : "确认写入 ERPNext 采购单价失败");
    } finally {
      if (version === generation.current) setConfirming(false);
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <section className="card">
        <h2 className="card-title">1. 选择待核价销售订单行并导入供应商报价</h2>
        <form onSubmit={handleGenerateDraft}>
          <div className="grid-2">
            <div className="field-group">
              <label className="field-label" htmlFor="pricing-tracker-select">
                选择已生成 PR 的销售订单行（SO Line Tracker）
              </label>
              <select
                id="pricing-tracker-select"
                className="select"
                value={trackerName}
                onChange={(e) => { clearDraft(); setTrackerName(e.target.value); }}
              >
                <option value="">-- 请选择或右侧手动输入追踪 ID --</option>
                {trackers.map((t) => (
                  <option key={t.name} value={t.name}>
                    {t.name} | {t.sales_order} | {t.item_code} ({t.current_stage})
                  </option>
                ))}
              </select>
            </div>
            <div className="field-group">
              <label className="field-label" htmlFor="pricing-tracker-input">
                追踪 ID
              </label>
              <input
                id="pricing-tracker-input"
                className="input"
                placeholder="例如 TRK-0002"
                value={trackerName}
                onChange={(e) => { clearDraft(); setTrackerName(e.target.value); }}
              />
            </div>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="pricing-raw-text">
              粘贴供应商报价文本（微信/邮件内容均可）
            </label>
            <textarea
              id="pricing-raw-text"
              className="textarea"
              placeholder="例如：供应商华南金属供应商报价：RM-STEEL-304 单价 31.5 元/Kg；RM-SCREW-M4 单价 0.52 元/Nos（供应商华东紧固件供应商）。"
              value={rawText}
              onChange={(e) => setRawText(e.target.value)}
            />
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="pricing-file">
              或上传供应商报价单（支持 .txt / .csv / .xlsx）
            </label>
            <input
              id="pricing-file"
              type="file"
              accept=".txt,.csv,.xlsx"
              onChange={(e) => setSelectedFile(e.target.files?.[0] || null)}
            />
          </div>

          <div className="row-actions">
            <button
              type="submit"
              className="btn btn-primary"
              disabled={confirming || loadingDraft || !trackerName.trim()}
            >
              {loadingDraft ? "正在匹配 PR 缺口与历史价..." : "匹配 PR 缺口并生成单价录入草案"}
            </button>
            <span className="muted">自动比对 ERP 历史采购单价并标注明显偏差，确认前不会写入 ERPNext</span>
          </div>
        </form>

        {error && <div className="alert alert-error">{error}</div>}
      </section>

      {convertResult && (
        <section className="card">
          <h2 className="card-title">2. 单价录入草案核对与历史价偏差预警</h2>
          <div className="row-actions" style={{ marginBottom: 10 }}>
            <span className="badge">来源：{convertResult.source_summary}</span>
            <span className="badge">PR 单号：{convertResult.draft.material_request || "未知"}</span>
            <span className="badge">
              模型：{convertResult.meta.provider} / {convertResult.meta.model}（{convertResult.meta.latency_ms}ms）
            </span>
            {convertResult.meta.fallback_used && (
              <span className="badge badge-warn">已回退规则解析</span>
            )}
          </div>

          {convertResult.draft.unmatched_pr_items.length > 0 && (
            <div className="alert alert-warning">
              当前 PR 仍有未匹配到报价的缺口物料：{convertResult.draft.unmatched_pr_items.join("、")}
            </div>
          )}
          {convertResult.draft.warnings.length > 0 && (
            <div className="alert alert-warning">{convertResult.draft.warnings.join("；")}</div>
          )}

          <div className="table-wrap" style={{ marginTop: 10 }}>
            <table>
              <thead>
                <tr>
                  <th>物料编码</th>
                  <th>PR缺口数量</th>
                  <th>指定供应商</th>
                  <th>报价币种</th>
                  <th>拟录入单价（ERP {convertResult.draft.target_currency || "未知"}）</th>
                  <th>最近历史价</th>
                  <th>历史价偏差提示</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {items.map((row, idx) => (
                  <tr key={`${idx}-${row.item_code}`}>
                    <td>
                      <div>
                        <strong>{row.item_code}</strong>
                      </div>
                      <div className="muted">
                        {row.item_name} {row.matched_pr_line ? "（已匹配PR）" : "（未匹配PR）"}
                      </div>
                    </td>
                    <td>
                      {row.pr_qty} {row.uom}
                    </td>
                    <td>
                      <input
                        className="input"
                        value={row.supplier}
                        onChange={(e) => updateItem(idx, { supplier: e.target.value })}
                      />
                    </td>
                    <td>{row.currency || "未注明"}</td>
                    <td>
                      <input
                        className="input"
                        type="number"
                        min="0.0001"
                        step="any"
                        value={row.unit_price}
                        onChange={(e) => updateItem(idx, { unit_price: Number(e.target.value) })}
                      />
                    </td>
                    <td>
                      {row.historical_latest_price !== null
                        ? `${row.historical_latest_price} ${row.currency}`
                        : "无历史价"}
                    </td>
                    <td>
                      <span className={deviationBadgeClass(row.deviation_level)}>
                        {row.deviation_pct !== null
                          ? `${row.deviation_pct > 0 ? "+" : ""}${row.deviation_pct}%`
                          : "无参考"}
                      </span>
                      <div className="muted" style={{ marginTop: 4 }}>
                        {row.deviation_note}
                      </div>
                    </td>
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

          <div className="row-actions" style={{ marginTop: 12, justifyContent: "flex-end" }}>
            <button
              type="button"
              className="btn btn-confirm"
              disabled={confirming || !!confirmedResult || trackerName.trim() !== convertResult.draft.tracker_name ||
                items.length === 0 || items.some((i) =>
                  !i.supplier || i.unit_price <= 0 || !i.currency ||
                  i.currency !== convertResult.draft.target_currency
                )}
              onClick={handleConfirmWrite}
            >
              {confirming ? "正在写入采购单价..." : "人工核价确认，写入 ERPNext 采购单价"}
            </button>
          </div>

          {confirmedResult && (
            <div className="alert alert-success">
              已写入 PR（{confirmedResult.material_request}）单价：当前阶段{" "}
              <strong>{confirmedResult.current_stage}</strong>，录价状态{" "}
              <strong>{confirmedResult.pricing_status}</strong>
              {confirmedResult.is_ready ? "（全部缺口物料已齐价，可执行拆单下单）" : `（${confirmedResult.blocking_reason}）`}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
