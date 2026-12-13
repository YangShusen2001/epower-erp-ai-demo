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
    ? providerConfig?.providers.ollama.model || "本地 Ollama"
    : `${providerConfig?.providers.openai_compatible.provider || "外部模型"} (${
        providerConfig?.providers.openai_compatible.model || "已配置模型"
      })`;

  return (
    <div className={`privacy-banner ${effectiveLocal ? "local" : ""}`} role="note">
      <div>
        <strong>{effectiveLocal ? "本地隐私模式已启用：" : "隐私与确认提示："}</strong>
        {effectiveLocal
          ? `输入文本/表格仅发送至本机或内网 Ollama（${modelLabel}），不经过公有云；生成结果均为“待确认草案”，必须经人工核对确认后才写入 ERPNext。`
          : `您粘贴或上传的原始文本/表格将发送至所选模型 ${modelLabel} 进行结构化解析。如涉及敏感供应商报价或客户图纸，可一键切换本地 Ollama；所有草案绝不跳过人工确认自动落库。`}
      </div>
      {!effectiveLocal && (
        <button type="button" className="btn" onClick={onSwitchToOllama}>
          一键切换本地 Ollama
        </button>
      )}
    </div>
  );
}
