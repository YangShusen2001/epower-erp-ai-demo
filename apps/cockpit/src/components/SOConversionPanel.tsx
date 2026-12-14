"use client";

import { useRef, useState } from "react";
import {
  extractErrorMessage,
  type RequestedProviderMode,
  type SOConfirmResponse,
  type SOConvertResponse,
  type SODraftLine,
} from "@/lib/types";

interface SOConversionPanelProps {
  providerMode: RequestedProviderMode;
  onWriteCompleted: () => void;
}

export function SOConversionPanel({ providerMode, onWriteCompleted }: SOConversionPanelProps) {
  const [rawText, setRawText] = useState("");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [loadingDraft, setLoadingDraft] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState("");

  const [convertResult, setConvertResult] = useState<SOConvertResponse | null>(null);
  const [customer, setCustomer] = useState("");
  const [deliveryDate, setDeliveryDate] = useState("");
  const [submitOnCreate, setSubmitOnCreate] = useState(true);
  const [items, setItems] = useState<SODraftLine[]>([]);
  const [confirmedResult, setConfirmedResult] = useState<SOConfirmResponse | null>(null);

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
      form.append("raw_text", rawText);
      form.append("provider_mode", providerMode);
      form.append("allow_fallback", "true");
      if (selectedFile) {
        form.append("file", selectedFile);
      }
      const resp = await fetch("/api/ai/api/v1/conversions/so/draft", {
        method: "POST",
        body: form,
      });
      const payload = await resp.json();
      if (version !== generation.current) return;
      if (!resp.ok) {
        setError(extractErrorMessage(payload, resp.status));
        return;
      }
      const data = payload as SOConvertResponse;
      setConvertResult(data);
      setCustomer(data.draft.customer);
      setDeliveryDate(data.draft.delivery_date || "");
      setItems(data.draft.items);
    } catch (err) {
      if (version !== generation.current) return;
      setError(err instanceof Error ? err.message : "生成销售订单（SO）草案失败");
    } finally {
      if (version === generation.current) setLoadingDraft(false);
    }
  }

  function updateItem(idx: number, patch: Partial<SODraftLine>) {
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
        delivery_date: deliveryDate || null,
        rate: null,
        matched_in_erp: false,
        notes: "",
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
      const resp = await fetch("/api/ai/api/v1/conversions/so/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          draft_id: convertResult.draft.draft_id,
          customer,
          delivery_date: deliveryDate,
          submit: submitOnCreate,
          items: items.map((row) => ({
            item_code: row.item_code,
            qty: Number(row.qty),
            delivery_date: row.delivery_date || deliveryDate,
            rate: row.rate !== null && row.rate !== undefined ? Number(row.rate) : null,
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
      setConfirmedResult(payload as SOConfirmResponse);
      onWriteCompleted();
    } catch (err) {
      if (version !== generation.current) return;
      setError(err instanceof Error ? err.message : "确认创建销售订单（SO）失败");
    } finally {
      if (version === generation.current) setConfirming(false);
    }
  }

  return (
    <div className="grid-2">
      <section className="card">
        <h2 className="card-title">1. 非结构化需求输入（客户邮件 / 聊天记录 / 表格）</h2>
        <form onSubmit={handleGenerateDraft}>
          <div className="field-group">
            <label className="field-label" htmlFor="so-raw-text">
              粘贴客户订货文本
            </label>
            <textarea
              id="so-raw-text"
              className="textarea"
              placeholder="例如：客户华东精密客户，要求 2026-12-30 交货，FG-LOCK-01 精密门锁外壳 50 件，FG-HINGE-02 不锈钢合页 100 件。"
              value={rawText}
              onChange={(e) => setRawText(e.target.value)}
            />
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="so-file">
              或上传需求文件（支持 .txt / .csv / .xlsx）
            </label>
            <input
              id="so-file"
              type="file"
              accept=".txt,.csv,.xlsx"
              onChange={(e) => setSelectedFile(e.target.files?.[0] || null)}
            />
          </div>

          <div className="row-actions">
            <button type="submit" className="btn btn-primary" disabled={confirming || loadingDraft}>
              {loadingDraft ? "正在解析生成草案..." : "AI 解析生成销售订单（SO）草案"}
            </button>
            <span className="muted">仅生成待确认草案，绝不自动写入 ERPNext</span>
          </div>
        </form>

        {error && <div className="alert alert-error">{error}</div>}
      </section>

      <section className="card">
        <h2 className="card-title">2. 销售订单（SO）待确认草案与人工核对</h2>
        {!convertResult ? (
          <p className="muted">请在左侧粘贴客户需求或上传表格并点击解析，生成草案后在此核对修改。</p>
        ) : (
          <>
            <div className="row-actions" style={{ marginBottom: 10 }}>
              <span className="badge">来源：{convertResult.source_summary}</span>
              <span className="badge">
                模型：{convertResult.meta.provider} / {convertResult.meta.model}（{convertResult.meta.latency_ms}ms）
              </span>
              {convertResult.meta.fallback_used && (
                <span className="badge badge-warn">已回退规则解析</span>
              )}
            </div>

            {convertResult.draft.missing_fields.length > 0 && (
              <div className="alert alert-warning">
                缺失字段提示：{convertResult.draft.missing_fields.join("、")}
              </div>
            )}
            {convertResult.draft.warnings.length > 0 && (
              <div className="alert alert-warning">
                {convertResult.draft.warnings.join("；")}
              </div>
            )}

            <div className="grid-2" style={{ marginTop: 12 }}>
              <div className="field-group">
                <label className="field-label">客户（Customer）</label>
                <input
                  className="input"
                  value={customer}
                  onChange={(e) => setCustomer(e.target.value)}
                  placeholder="填写 ERPNext 客户名称"
                />
              </div>
              <div className="field-group">
                <label className="field-label">订单交期（YYYY-MM-DD）</label>
                <input
                  className="input"
                  value={deliveryDate}
                  onChange={(e) => setDeliveryDate(e.target.value)}
                  placeholder="2026-12-30"
                />
              </div>
            </div>

            <div className="table-wrap" style={{ marginTop: 8 }}>
              <table>
                <thead>
                  <tr>
                    <th>成品编码</th>
                    <th>数量</th>
                    <th>单位</th>
                    <th>行交期</th>
                    <th>单价（可选）</th>
                    <th>ERP匹配</th>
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
                          min="0.001"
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
                        <input
                          className="input"
                          value={row.delivery_date || ""}
                          onChange={(e) => updateItem(idx, { delivery_date: e.target.value || null })}
                        />
                      </td>
                      <td>
                        <input
                          className="input"
                          type="number"
                          min="0"
                          step="any"
                          value={row.rate ?? ""}
                          onChange={(e) =>
                            updateItem(idx, {
                              rate: e.target.value === "" ? null : Number(e.target.value),
                            })
                          }
                        />
                      </td>
                      <td>
                        <span className={`badge ${row.matched_in_erp ? "badge-ok" : "badge-warn"}`}>
                          {row.matched_in_erp ? "已匹配" : "待核对"}
                        </span>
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

            <div className="row-actions" style={{ marginTop: 12, justifyContent: "space-between" }}>
              <div className="row-actions">
                <button type="button" className="btn" onClick={addRow}>
                  + 新增成品行
                </button>
                <label className="muted" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <input
                    type="checkbox"
                    checked={submitOnCreate}
                    onChange={(e) => setSubmitOnCreate(e.target.checked)}
                  />
                  创建后正式提交（自动生成 SO Line 追踪）
                </label>
              </div>
              <button
                type="button"
                className="btn btn-confirm"
                disabled={confirming || !!confirmedResult || items.length === 0 || !customer || !deliveryDate}
                onClick={handleConfirmWrite}
              >
                {confirming ? "正在写入 ERPNext..." : "人工核对无误，确认写入 ERPNext"}
              </button>
            </div>

            {confirmedResult && (
              <div className="alert alert-success">
                已写入 ERPNext 销售订单（SO）：<strong>{confirmedResult.sales_order}</strong>（状态 docstatus=
                {confirmedResult.docstatus}），已自动生成追踪行：
                {confirmedResult.trackers.length > 0 ? confirmedResult.trackers.join("、") : "草稿未提交"}
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}
