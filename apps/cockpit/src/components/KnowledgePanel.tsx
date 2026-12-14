"use client";

import { useCallback, useEffect, useState } from "react";
import {
  extractErrorMessage,
  type AuditMetricEntry,
  type KnowledgeCategory,
  type KnowledgeChunkHit,
  type KnowledgeDocument,
} from "@/lib/types";

export function KnowledgePanel() {
  const [title, setTitle] = useState("");
  const [category, setCategory] = useState<KnowledgeCategory>("工程SOP");
  const [tags, setTags] = useState("");
  const [content, setContent] = useState("");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [saving, setSaving] = useState(false);

  const [docs, setDocs] = useState<KnowledgeDocument[]>([]);
  const [query, setQuery] = useState("");
  const [searchCat, setSearchCat] = useState<"" | KnowledgeCategory>("");
  const [hits, setHits] = useState<KnowledgeChunkHit[]>([]);
  const [searching, setSearching] = useState(false);

  const [auditEntries, setAuditEntries] = useState<AuditMetricEntry[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const refreshAll = useCallback(async () => {
    try {
      const [docsResp, auditResp] = await Promise.all([
        fetch("/api/ai/api/v1/knowledge/documents", { cache: "no-store" }),
        fetch("/api/ai/api/v1/audit/metrics?limit=30", { cache: "no-store" }),
      ]);
      if (docsResp.ok) {
        const docsJson = (await docsResp.json()) as { documents: KnowledgeDocument[] };
        setDocs(docsJson.documents || []);
      }
      if (auditResp.ok) {
        const auditJson = (await auditResp.json()) as AuditMetricEntry[];
        setAuditEntries(auditJson || []);
      }
    } catch {
      // Ignore transient refresh failure; user actions display explicit errors.
    }
  }, []);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  async function handleIngest(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setNotice("");
    setSaving(true);
    try {
      const form = new FormData();
      form.append("title", title);
      form.append("category", category);
      form.append("tags", tags);
      form.append("raw_text", content);
      if (uploadFile) {
        form.append("file", uploadFile);
      }
      const resp = await fetch("/api/ai/api/v1/knowledge/documents/upload", {
        method: "POST",
        body: form,
      });
      const payload = await resp.json();
      if (!resp.ok) {
        setError(extractErrorMessage(payload, resp.status));
        return;
      }
      const created = payload as KnowledgeDocument;
      setNotice(`已导入知识文档「${created.title}」（切分 ${created.chunk_count} 个检索片段）`);
      setTitle("");
      setTags("");
      setContent("");
      setUploadFile(null);
      await refreshAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "导入知识文档失败");
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(docId: string) {
    setError("");
    const resp = await fetch(`/api/ai/api/v1/knowledge/documents/${docId}`, {
      method: "DELETE",
    });
    if (!resp.ok) {
      const payload = await resp.json().catch(() => ({}));
      setError(extractErrorMessage(payload, resp.status));
      return;
    }
    await refreshAll();
  }

  async function handleSearch(e: React.FormEvent) {
    e.preventDefault();
    if (!query.trim()) return;
    setError("");
    setSearching(true);
    try {
      const resp = await fetch("/api/ai/api/v1/knowledge/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          query,
          top_k: 5,
          category: searchCat || null,
        }),
      });
      const payload = await resp.json();
      if (!resp.ok) {
        setError(extractErrorMessage(payload, resp.status));
        return;
      }
      const data = payload as { hits: KnowledgeChunkHit[] };
      setHits(data.hits || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "检索测试失败");
    } finally {
      setSearching(false);
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {error && <div className="alert alert-error">{error}</div>}
      {notice && <div className="alert alert-success">{notice}</div>}

      <div className="grid-2">
        <section className="card">
          <h2 className="card-title">1. 上传或粘贴工程参考资料（SOP / 历史 BOM / 常见驳回经验）</h2>
          <form onSubmit={handleIngest}>
            <div className="grid-2">
              <div className="field-group">
                <label className="field-label">文档标题</label>
                <input
                  className="input"
                  required
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="例如：户外锁具 304 不锈钢紧固 SOP"
                />
              </div>
              <div className="field-group">
                <label className="field-label">知识分类</label>
                <select
                  className="select"
                  value={category}
                  onChange={(e) => setCategory(e.target.value as KnowledgeCategory)}
                >
                  <option value="工程SOP">工程SOP</option>
                  <option value="历史BOM案例">历史BOM案例</option>
                  <option value="常见驳回经验">常见驳回经验</option>
                </select>
              </div>
            </div>
            <div className="field-group">
              <label className="field-label">标签（逗号分隔）</label>
              <input
                className="input"
                value={tags}
                onChange={(e) => setTags(e.target.value)}
                placeholder="304不锈钢, 门锁, 防松"
              />
            </div>
            <div className="field-group">
              <label className="field-label">正文内容（或下方上传 .txt / .md / .csv / .xlsx）</label>
              <textarea
                className="textarea"
                value={content}
                onChange={(e) => setContent(e.target.value)}
                placeholder="输入工程规范要点、历史相似成品 BOM 配比或研发主管常见驳回原因..."
              />
            </div>
            <div className="field-group">
              <input
                type="file"
                accept=".txt,.md,.csv,.xlsx"
                onChange={(e) => setUploadFile(e.target.files?.[0] || null)}
              />
            </div>
            <button type="submit" className="btn btn-primary" disabled={saving || !title.trim()}>
              {saving ? "正在切分入库..." : "导入并建立本地混合检索索引"}
            </button>
          </form>
        </section>

        <section className="card">
          <h2 className="card-title">2. 测试工程知识库检索命中效果</h2>
          <form onSubmit={handleSearch} className="row-actions" style={{ marginBottom: 12 }}>
            <input
              className="input"
              style={{ flex: 1, minWidth: 200 }}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="输入工艺关键词或物料编码，如 304 门锁 RM-SCREW-M4"
            />
            <select
              className="select"
              style={{ width: 150 }}
              value={searchCat}
              onChange={(e) => setSearchCat(e.target.value as "" | KnowledgeCategory)}
            >
              <option value="">全部分类</option>
              <option value="工程SOP">工程SOP</option>
              <option value="历史BOM案例">历史BOM案例</option>
              <option value="常见驳回经验">常见驳回经验</option>
            </select>
            <button type="submit" className="btn btn-primary" disabled={searching || !query.trim()}>
              {searching ? "检索中..." : "测试检索"}
            </button>
          </form>

          {hits.length === 0 ? (
            <p className="muted">输入查询词测试本地混合检索（BM25 + TF-IDF 余弦相似度），返回带来源标识的片段。</p>
          ) : (
            hits.map((hit) => (
              <div key={hit.source_id} className="citation-card">
                <div className="citation-head">
                  <span>
                    [{hit.source_id}] {hit.title}
                  </span>
                  <span className="badge">
                    {hit.category} · 得分 {hit.score.toFixed(3)}
                  </span>
                </div>
                <div style={{ fontSize: 13, whiteSpace: "pre-wrap" }}>{hit.snippet}</div>
              </div>
            ))
          )}
        </section>
      </div>

      <section className="card">
        <h2 className="card-title">3. 已入库工程知识文档（{docs.length} 篇）</h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>标题</th>
                <th>分类</th>
                <th>来源</th>
                <th>片段数</th>
                <th>标签</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {docs.length === 0 ? (
                <tr>
                  <td colSpan={6} className="muted">
                    暂无工程知识库文档
                  </td>
                </tr>
              ) : (
                docs.map((doc) => (
                  <tr key={doc.doc_id}>
                    <td>
                      <strong>{doc.title}</strong>
                    </td>
                    <td>
                      <span className="badge">{doc.category}</span>
                    </td>
                    <td>{doc.source_name}</td>
                    <td>{doc.chunk_count}</td>
                    <td>{doc.tags.join("、") || "-"}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-danger"
                        onClick={() => void handleDelete(doc.doc_id)}
                      >
                        删除
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <div className="row-actions" style={{ justifyContent: "space-between", marginBottom: 8 }}>
          <h2 className="card-title" style={{ margin: 0 }}>
            4. AI 使用记录（已脱敏，不保存原始报价与客户聊天内容）
          </h2>
          <button type="button" className="btn" onClick={() => void refreshAll()}>
            刷新记录
          </button>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>时间</th>
                <th>入口</th>
                <th>模型</th>
                <th>耗时</th>
                <th>调用工具</th>
                <th>格式校验</th>
                <th>回退标记</th>
                <th>确认落库</th>
              </tr>
            </thead>
            <tbody>
              {auditEntries.length === 0 ? (
                <tr>
                  <td colSpan={8} className="muted">
                    暂无调用指标记录
                  </td>
                </tr>
              ) : (
                auditEntries.map((item, idx) => (
                  <tr key={`${item.timestamp}-${idx}`}>
                    <td>{item.timestamp.slice(0, 19).replace("T", " ")}</td>
                    <td>{item.endpoint}</td>
                    <td>
                      {item.provider} / {item.model}
                    </td>
                    <td>{item.latency_ms} ms</td>
                    <td>{item.tool_calls && item.tool_calls.length > 0 ? item.tool_calls.join(", ") : "-"}</td>
                    <td>
                      <span className={`badge ${item.validation_passed ? "badge-ok" : "badge-danger"}`}>
                        {item.validation_passed ? "通过" : "未通过"}
                      </span>
                    </td>
                    <td>{item.fallback_used ? "已回退规则" : "否"}</td>
                    <td>{item.confirmed_write ? "是" : "草案"}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
