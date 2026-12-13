"use client";

import { useCallback, useEffect, useState } from "react";
import { BOMConversionPanel } from "@/components/BOMConversionPanel";
import { KnowledgePanel } from "@/components/KnowledgePanel";
import { PricingConversionPanel } from "@/components/PricingConversionPanel";
import { PrivacyBanner } from "@/components/PrivacyBanner";
import { SOConversionPanel } from "@/components/SOConversionPanel";
import type {
  ProviderConfigSummary,
  RequestedProviderMode,
  TrackerSummary,
} from "@/lib/types";

type ActiveTab = "so" | "bom" | "pricing" | "knowledge";

interface CockpitShellProps {
  erpnextUrl: string;
}

export function CockpitShell({ erpnextUrl }: CockpitShellProps) {
  const [activeTab, setActiveTab] = useState<ActiveTab>("so");
  const [providerMode, setProviderMode] = useState<RequestedProviderMode>("default");
  const [providerConfig, setProviderConfig] = useState<ProviderConfigSummary | null>(null);
  const [trackers, setTrackers] = useState<TrackerSummary[]>([]);

  const loadContext = useCallback(async () => {
    try {
      const [cfgResp, trackersResp] = await Promise.all([
        fetch("/api/ai/api/v1/config/providers", { cache: "no-store" }),
        fetch("/api/ai/api/v1/erp/trackers", { cache: "no-store" }),
      ]);
      if (cfgResp.ok) {
        setProviderConfig((await cfgResp.json()) as ProviderConfigSummary);
      }
      if (trackersResp.ok) {
        const list = (await trackersResp.json()) as TrackerSummary[];
        setTrackers(Array.isArray(list) ? list : []);
      }
    } catch {
      // Allow UI to stay usable even if ERPNext credentials are not yet configured.
    }
  }, []);

  useEffect(() => {
    void loadContext();
  }, [loadContext]);

  const effectiveLocal =
    providerMode === "ollama" ||
    (providerMode === "default" && Boolean(providerConfig?.active_is_local));

  return (
    <div className="shell">
      <header className="topbar">
        <div>
          <h1 className="topbar-title">离散制造 ERP AI 转化驾驶舱</h1>
          <p className="topbar-sub">
            非结构化单据转化草案 · 本地嵌入式工程知识库（RAG） · 人工确认后写入 ERPNext
          </p>
        </div>

        <div className="topbar-controls">
          <span className={`badge ${effectiveLocal ? "badge-local" : "badge-cloud"}`}>
            {effectiveLocal
              ? `本地模型：${providerConfig?.providers.ollama.model || "Ollama"}`
              : `外部模型：${providerConfig?.active_provider || "deepseek"} / ${
                  providerConfig?.active_model || "已配置"
                }`}
          </span>

          <select
            aria-label="选择 AI 模型路由"
            className="select"
            style={{ width: 210 }}
            value={providerMode}
            onChange={(e) => setProviderMode(e.target.value as RequestedProviderMode)}
          >
            <option value="default">跟随环境变量默认模型</option>
            <option value="openai_compatible">外部兼容模型（DeepSeek/Gemini/OpenAI）</option>
            <option value="ollama">本地 Ollama（离线隐私优先）</option>
          </select>

          <a href={erpnextUrl} target="_blank" rel="noreferrer" className="btn">
            打开 ERPNext 原生工作台
          </a>
        </div>
      </header>

      <nav className="tabs" aria-label="驾驶舱功能导航">
        <button
          type="button"
          className={`tab-btn ${activeTab === "so" ? "active" : ""}`}
          onClick={() => setActiveTab("so")}
        >
          销售订单（SO）草案转化
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === "bom" ? "active" : ""}`}
          onClick={() => setActiveTab("bom")}
        >
          物料清单（BOM）草案 + RAG
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === "pricing" ? "active" : ""}`}
          onClick={() => setActiveTab("pricing")}
        >
          采购单价录入草案
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === "knowledge" ? "active" : ""}`}
          onClick={() => setActiveTab("knowledge")}
        >
          工程知识库 & AI 审计
        </button>
      </nav>

      <main className="main">
        {activeTab !== "knowledge" && (
          <PrivacyBanner
            providerMode={providerMode}
            providerConfig={providerConfig}
            onSwitchToOllama={() => setProviderMode("ollama")}
          />
        )}

        {activeTab === "so" && (
          <SOConversionPanel providerMode={providerMode} onWriteCompleted={() => void loadContext()} />
        )}
        {activeTab === "bom" && (
          <BOMConversionPanel
            providerMode={providerMode}
            trackers={trackers}
            onWriteCompleted={() => void loadContext()}
          />
        )}
        {activeTab === "pricing" && (
          <PricingConversionPanel
            providerMode={providerMode}
            trackers={trackers}
            onWriteCompleted={() => void loadContext()}
          />
        )}
        {activeTab === "knowledge" && <KnowledgePanel />}
      </main>
    </div>
  );
}
