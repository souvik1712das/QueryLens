export type DialectName = "auto" | "esql" | "dsl";
export type AuthMode = "basic" | "api_key";

export interface Settings {
  provider_url: string;
  model: string;
  es_host: string;
  es_user: string;
  es_password_set: boolean;
  es_api_key_set: boolean;
  es_verify_tls: boolean;
  index: string;
  time_field: string;
  domain: string;
  mapping: string;
  dialect: DialectName;
  es_connected: boolean;
  es_version: string;
  esql_available: boolean;
  db_path: string;
  plan_ttl_s: number;
}

export interface SettingsUpdate {
  provider_url?: string;
  model?: string;
  es_host?: string;
  es_user?: string;
  es_password?: string;
  es_api_key?: string;
  es_verify_tls?: boolean;
  index?: string;
  time_field?: string;
  domain?: string;
  mapping?: string;
  dialect?: DialectName;
}

export interface EvaluatorIssue {
  category: string;
  severity: "blocker" | "warning";
  evidence_question: string;
  evidence_query_path: string;
  fix: string;
  source: string;
}

export interface EvaluatorReport {
  verdict: string;
  confidence: number;
  issues: EvaluatorIssue[];
  clarification_needed: string | null;
  error: string | null;
  blocker_count: number;
  warning_count: number;
}

export interface ValidationIssue {
  severity: "blocker" | "warning";
  category: string;
  message: string;
  path: string;
}

export interface ValidationReport {
  ok: boolean;
  summary: string;
  issues: ValidationIssue[];
}

export interface Risk {
  level: "low" | "medium" | "high";
  reasons: string[];
  pii_fields: string[];
}

export interface PlanResponse {
  plan_id: string;
  query_hash: string;
  question: string;
  original_question: string;
  rewrite: {
    original: string;
    question: string;
    rewritten: boolean;
    used_history: boolean;
    reason: string;
    error: string | null;
    history_turns: number;
  } | null;
  conversation_id: string | null;
  user_message_id: number | null;
  assistant_message_id: number | null;
  index: string;
  time_field: string;
  from_ts: string;
  to_ts: string;
  dialect: "esql" | "dsl";
  dialect_reason: string;
  intent: Record<string, unknown>;
  intent_summary: string;
  query_text: string;
  evaluator: EvaluatorReport;
  validation: ValidationReport;
  risk: Risk;
  attempts: number;
  elapsed_s: number;
  trace_id: string;
  notes: string;
  ready: boolean;
  error: string | null;
  created_at: string;
  expires_at: string;
}

export interface ExecuteResponse {
  plan_id: string;
  run_id: number | null;
  question: string;
  dialect: "esql" | "dsl";
  query_text: string;
  query_hash: string;
  intent_summary: string;
  evaluator: EvaluatorReport;
  risk: Risk;
  result_meta: Record<string, unknown>;
  records: Record<string, unknown>[];
  raw: unknown;
  answer: string;
  interpret_error: string | null;
  trace_id: string;
  executed_at: string;
  timings: Record<string, number>;
}

export interface FreshnessSnapshot {
  status: "fresh" | "aging" | "stale" | "unknown" | "unavailable";
  index: string;
  time_field: string;
  checked_at: string;
  newest_at: string | null;
  oldest_at: string | null;
  age_seconds: number | null;
  docs_total: number;
  docs_last_5m: number;
  docs_last_1h: number;
  rate_per_minute: number;
  fresh_minutes: number;
  stale_minutes: number;
  message: string;
}

export interface LookupCandidate {
  field: string;
  query_field: string;
  label: string;
  confidence: number;
  reason: string;
  kind: string;
}

export interface LookupSuggestResponse {
  value: string;
  kind: string;
  candidates: LookupCandidate[];
}

export interface CanvasPoint {
  label: string;
  value: number | string | null;
}

export interface CanvasItem {
  id: string;
  conversation_id: string;
  kind: "kpi" | "chart";
  title: string;
  subtitle: string;
  answer: string;
  headline: string;
  series: CanvasPoint[];
  source_run_id: number | null;
  created_at: string;
}

export interface CanvasItemCreate {
  conversation_id: string;
  kind: "kpi" | "chart";
  title: string;
  subtitle?: string;
  answer?: string;
  headline?: string;
  series?: CanvasPoint[];
  source_run_id?: number | null;
}

export interface Conversation {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface StoredMessage {
  id: number;
  conversation_id: string;
  role: "user" | "assistant" | "system";
  content: string;
  created_at: string;
  metadata: Record<string, unknown>;
}

export interface Preset {
  key: string;
  label: string;
  index: string;
  time_field: string;
  domain: string;
  mapping: string;
}

export interface DiscoverResponse {
  index: string;
  time_field: string;
  source: string;
  mapping_hash: string;
  counts: Record<string, number>;
  fields: Record<string, string[]>;
  prompt_context: string;
}
