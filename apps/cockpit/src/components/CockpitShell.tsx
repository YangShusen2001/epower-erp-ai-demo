"use client";

import { useCallback, useEffect, useState } from "react";
import { BOMConversionPanel } from "@/components/BOMConversionPanel";
import { KnowledgePanel } from "@/components/KnowledgePanel";
import { PricingConversionPanel } from "@/components/PricingConversionPanel";
import { PrivacyBanner } from "@/components/PrivacyBanner";
import { SOConversionPanel } from "@/components/SOConversionPanel";
import { TrackingAgentPanel } from "@/components/TrackingAgentPanel";
import type {
  ProviderConfigSummary,
  RequestedProviderMode,
  TrackerSummary,
} from "@/lib/types";

type ActiveTab = "so" | "bom" | "pricing" | "tracking" | "knowledge";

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
          <h1 className="topbar-title">ERP 智能录单助手</h1>
          <p className="topbar-sub">
            粘贴邮件/聊天文本或上传表格 · 自动整理成单据草稿 · 人工核对确认后写入 ERP
          </p>
        </div>

        <div className="topbar-controls">
          <span className={`badge ${effectiveLocal ? "badge-local" : "badge-cloud"}`}>
            {effectiveLocal
              ? `本机离线 AI：${providerConfig?.providers.ollama.model || "Ollama"}`
              : `云端 AI：${providerConfig?.active_provider || "deepseek"} / ${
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
            <option value="default">使用默认 AI 模型</option>
            <option value="openai_compatible">云端 AI 模型（在线）</option>
            <option value="ollama">本机离线 AI（数据不出内网）</option>
          </select>

          <a href={erpnextUrl} target="_blank" rel="noreferrer" className="btn">
            打开 ERP 主系统
          </a>
        </div>
      </header>

      <nav className="tabs" aria-label="功能导航">
        <button
          type="button"
          className={`tab-btn ${activeTab === "so" ? "active" : ""}`}
          onClick={() => setActiveTab("so")}
        >
          帮我录销售订单（SO）
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === "bom" ? "active" : ""}`}
          onClick={() => setActiveTab("bom")}
        >
          帮我写物料清单（BOM）
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === "pricing" ? "active" : ""}`}
          onClick={() => setActiveTab("pricing")}
        >
          帮我录采购单价
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === "tracking" ? "active" : ""}`}
          onClick={() => setActiveTab("tracking")}
        >
          智能跟单与单单诊断
        </button>
        <button
          type="button"
          className={`tab-btn ${activeTab === "knowledge" ? "active" : ""}`}
          onClick={() => setActiveTab("knowledge")}
        >
          工程资料库与使用记录
        </button>
      </nav>

      <main className="main">
        {activeTab !== "knowledge" && activeTab !== "tracking" && (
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
        {activeTab === "tracking" && (
          <TrackingAgentPanel
            providerMode={providerMode}
            providerConfig={providerConfig}
            trackers={trackers}
            onSwitchToOllama={() => setProviderMode("ollama")}
          />
        )}
        {activeTab === "knowledge" && <KnowledgePanel />}
      </main>
    </div>
  );
}
