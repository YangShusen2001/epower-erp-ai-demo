export type RequestedProviderMode = "default" | "openai_compatible" | "ollama";

export type KnowledgeCategory = "工程SOP" | "历史BOM案例" | "常见驳回经验";

export interface ProviderConfigSummary {
  default_mode: "openai_compatible" | "ollama";
  active_provider: string;
  active_model: string;
  active_is_local: boolean;
  providers: {
    openai_compatible: { provider: string; model: string; is_local: boolean };
    ollama: { provider: string; model: string; is_local: boolean };
  };
}

export interface PrivacyNotice {
  provider: string;
  model: string;
  is_local: boolean;
  message: string;
  supports_ollama_switch: boolean;
}

export interface ConversionMeta {
  provider: string;
  model: string;
  is_local: boolean;
  latency_ms: number;
  validation_passed: boolean;
  fallback_used: boolean;
  requires_human_confirmation: true;
  privacy_notice: PrivacyNotice;
}

export interface TrackerSummary {
  name: string;
  sales_order: string;
  customer: string;
  item_code: string;
  item_name: string;
  qty: number;
  uom: string;
  delivery_date: string;
  current_stage: string;
  active_bom?: string;
  bom_review_status?: string;
  material_request?: string;
  pricing_status?: string;
}

export interface SODraftLine {
  item_code: string;
  item_name: string;
  qty: number;
  uom: string;
  delivery_date: string | null;
  rate: number | null;
  matched_in_erp: boolean;
  notes: string;
}

export interface SODraft {
  draft_id: string;
  customer: string;
  customer_matched_in_erp: boolean;
  delivery_date: string | null;
  remarks: string;
  items: SODraftLine[];
  missing_fields: string[];
  warnings: string[];
}

export interface SOConvertResponse {
  draft: SODraft;
  meta: ConversionMeta;
  source_summary: string;
}

export interface SOConfirmResponse {
  confirmed: true;
  sales_order: string;
  docstatus: number;
  customer: string;
  delivery_date: string;
  trackers: string[];
}

export interface KnowledgeChunkHit {
  source_id: string;
  doc_id: string;
  title: string;
  category: KnowledgeCategory;
  source_name: string;
  chunk_index: number;
  score: number;
  snippet: string;
  tags: string[];
}

export interface KnowledgeDocument {
  doc_id: string;
  title: string;
  category: KnowledgeCategory;
  source_name: string;
  tags: string[];
  chunk_count: number;
  char_count: number;
  created_at: string;
}

export interface BOMDraftLine {
  item_code: string;
  item_name: string;
  qty: number;
  uom: string;
  matched_in_erp: boolean;
  source_citation: string;
  rationale: string;
}

export interface BOMDraft {
  draft_id: string;
  tracker_name: string;
  finished_item_code: string;
  items: BOMDraftLine[];
  engineering_notes: string;
  missing_fields: string[];
  warnings: string[];
}

export interface BOMConvertResponse {
  draft: BOMDraft;
  rag_citations: KnowledgeChunkHit[];
  meta: ConversionMeta;
}

export interface BOMConfirmResponse {
  confirmed: true;
  bom_name: string;
  tracker: string;
  revision_no: number;
  review_status: string;
}

export type DeviationLevel = "normal" | "warning" | "high" | "no_history";

export interface PricingDraftLine {
  material_request_item: string;
  item_code: string;
  item_name: string;
  pr_qty: number;
  uom: string;
  supplier: string;
  supplier_matched_in_erp: boolean;
  unit_price: number;
  currency: string;
  matched_pr_line: boolean;
  historical_latest_price: number | null;
  historical_avg_price: number | null;
  deviation_pct: number | null;
  deviation_level: DeviationLevel;
  deviation_note: string;
  notes: string;
}

export interface PricingDraft {
  draft_id: string;
  target_currency: string;
  tracker_name: string;
  material_request: string;
  items: PricingDraftLine[];
  unmatched_pr_items: string[];
  missing_fields: string[];
  warnings: string[];
}

export interface PricingConvertResponse {
  draft: PricingDraft;
  meta: ConversionMeta;
  source_summary: string;
}

export interface PricingConfirmResponse {
  confirmed: true;
  tracker: string;
  material_request: string;
  current_stage: string;
  pricing_status: string;
  is_ready: boolean;
  missing_count: number;
  blocking_reason: string;
}

export interface AuditMetricEntry {
  timestamp: string;
  endpoint: string;
  provider: string;
  model: string;
  latency_ms: number;
  validation_passed: boolean;
  fallback_used: boolean;
  confirmed_write: boolean;
  rag_hit_count: number;
  input_kind: string;
  status: string;
  error_code: string;
}

export function extractErrorMessage(payload: unknown, status: number): string {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = (payload as { detail: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) {
      return detail;
    }
    if (Array.isArray(detail)) {
      return detail
        .map((item) =>
          item && typeof item === "object" && "msg" in item
            ? String((item as { msg: unknown }).msg)
            : JSON.stringify(item),
        )
        .join("；");
    }
  }
  return `请求失败（HTTP ${status}）`;
}
