import type {
  CanvasItem,
  CanvasItemCreate,
  Conversation,
  DiscoverResponse,
  ExecuteResponse,
  FreshnessSnapshot,
  LookupSuggestResponse,
  PlanResponse,
  Preset,
  Settings,
  SettingsUpdate,
  StoredMessage,
} from "./types";

const BASE = (import.meta.env.VITE_API_BASE as string | undefined) ?? "";

export class ApiError extends Error {
  status: number;
  details: Record<string, unknown>;

  constructor(message: string, status: number, details: Record<string, unknown>) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.details = details;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  const text = await response.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  if (!response.ok) {
    const payload = (data ?? {}) as Record<string, unknown>;
    const detail =
      typeof payload.detail === "string"
        ? payload.detail
        : `Request failed (${response.status})`;
    throw new ApiError(detail, response.status, payload);
  }
  return data as T;
}

export function getSettings(): Promise<Settings> {
  return request<Settings>("/api/settings");
}

export function updateSettings(update: SettingsUpdate): Promise<Settings> {
  return request<Settings>("/api/settings", {
    method: "PUT",
    body: JSON.stringify(update),
  });
}

export function getModels(): Promise<{ models: string[] }> {
  return request<{ models: string[] }>("/api/models");
}

export function testProvider(): Promise<{
  ok: boolean;
  detail: string;
  models: string[];
  model: string;
}> {
  return request("/api/provider/test", { method: "POST" });
}

export function testEs(): Promise<{
  connected: boolean;
  host: string;
  version: string;
  esql_available: boolean;
}> {
  return request("/api/es/test", { method: "POST" });
}

export function discoverSchema(): Promise<DiscoverResponse> {
  return request<DiscoverResponse>("/api/schema/discover", { method: "POST" });
}

export function getPresets(): Promise<{ presets: Preset[] }> {
  return request<{ presets: Preset[] }>("/api/presets");
}

export function getFreshness(refresh = false): Promise<FreshnessSnapshot> {
  return request<FreshnessSnapshot>(
    `/api/freshness${refresh ? "?refresh=true" : ""}`,
  );
}

export interface PlanRequest {
  question: string;
  from_ts: string;
  to_ts: string;
  dialect?: string;
  feedback?: string | null;
  conversation_id?: string | null;
  replace_message_id?: number | null;
}

export function planQuery(body: PlanRequest): Promise<PlanResponse> {
  return request<PlanResponse>("/api/plan", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export interface ExecuteRequest {
  plan_id: string;
  query_hash: string;
  approved: boolean;
  edited_query?: string | null;
  interpret?: boolean;
}

export function executePlan(body: ExecuteRequest): Promise<ExecuteResponse> {
  return request<ExecuteResponse>("/api/execute", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export interface LookupRequest {
  value: string;
  field?: string | null;
  from_ts: string;
  to_ts: string;
  conversation_id?: string | null;
}

export function createLookupPlan(body: LookupRequest): Promise<PlanResponse> {
  return request<PlanResponse>("/api/lookup", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function suggestLookup(value: string): Promise<LookupSuggestResponse> {
  return request<LookupSuggestResponse>("/api/lookup/suggest", {
    method: "POST",
    body: JSON.stringify({ value }),
  });
}

export function listCanvas(
  conversationId: string,
): Promise<{ items: CanvasItem[]; conversation_id: string }> {
  return request(`/api/canvas?conversation_id=${encodeURIComponent(conversationId)}`);
}

export function pinCanvasItem(
  payload: CanvasItemCreate,
): Promise<{ item: CanvasItem }> {
  return request("/api/canvas", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function unpinCanvasItem(
  conversationId: string,
  itemId: string,
): Promise<{ ok: boolean }> {
  return request(
    `/api/canvas/${encodeURIComponent(itemId)}?conversation_id=${encodeURIComponent(conversationId)}`,
    { method: "DELETE" },
  );
}

export function clearCanvas(
  conversationId: string,
): Promise<{ ok: boolean; cleared: number }> {
  return request(
    `/api/canvas?conversation_id=${encodeURIComponent(conversationId)}`,
    { method: "DELETE" },
  );
}

export function listConversations(): Promise<{ conversations: Conversation[] }> {
  return request("/api/conversations");
}

export function createConversation(
  title = "New conversation",
): Promise<{ conversation: Conversation }> {
  return request("/api/conversations", {
    method: "POST",
    body: JSON.stringify({ title }),
  });
}

export function getConversation(conversationId: string): Promise<{
  conversation: Conversation;
  messages: StoredMessage[];
}> {
  return request(`/api/conversations/${encodeURIComponent(conversationId)}`);
}

export function deleteConversation(
  conversationId: string,
): Promise<{ ok: boolean }> {
  return request(`/api/conversations/${encodeURIComponent(conversationId)}`, {
    method: "DELETE",
  });
}

export function sendFeedback(
  runId: number | null,
  rating: 1 | -1,
  comment = "",
): Promise<{ ok: boolean }> {
  return request<{ ok: boolean }>("/api/feedback", {
    method: "POST",
    body: JSON.stringify({ run_id: runId, rating, comment }),
  });
}
