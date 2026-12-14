"use client";

import type { ProviderConfigSummary, RequestedProviderMode } from "@/lib/types";

interface PrivacyBannerProps {
  providerMode: RequestedProviderMode;
  providerConfig: ProviderConfigSummary | null;
  onSwitchToOllama: () => void;
}

export function PrivacyBanner({
  providerMode,
  providerConfig,
  onSwitchToOllama,
}: PrivacyBannerProps) {
  const effectiveLocal =
    providerMode === "ollama" ||
    (providerMode === "default" && Boolean(providerConfig?.active_is_local));

  const modelLabel = effectiveLocal
    ? providerConfig?.providers.ollama.model || "本机离线 AI"
    : `${providerConfig?.providers.openai_compatible.provider || "云端模型"} (${
        providerConfig?.providers.openai_compatible.model || "已配置模型"
      })`;

  return (
    <div className={`privacy-banner ${effectiveLocal ? "local" : ""}`} role="note">
      <div>
        <strong>{effectiveLocal ? "本机离线模式已启用：" : "数据隐私与确认提醒："}</strong>
        {effectiveLocal
          ? `您输入的文本或表格仅在本机/内网 AI（${modelLabel}）中处理，不会发往外部网络；生成的都是“待确认草稿”，必须由您核对点击确认后才会写入 ERP。`
          : `您粘贴或上传的文本/表格将发送至云端 AI（${modelLabel}）整理成草稿。如涉及敏感报价或图纸参数，可随时点击右侧切换为“本机离线 AI”；所有草稿必须由您核对确认后才会写入 ERP。`}
      </div>
      {!effectiveLocal && (
        <button type="button" className="btn" onClick={onSwitchToOllama}>
          一键切换本机离线 AI
        </button>
      )}
    </div>
  );
}
