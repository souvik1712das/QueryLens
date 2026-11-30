import { useEffect, useMemo, useState } from "react";
import type { KeyboardEvent } from "react";

import * as api from "./api";
import { buildCanvasCard } from "./canvas";
import CanvasPanel from "./components/CanvasPanel";
import FreshnessBadge from "./components/FreshnessBadge";
import HistoryCard from "./components/HistoryCard";
import LookupBar from "./components/LookupBar";
import PlanCard from "./components/PlanCard";
import ResultCard from "./components/ResultCard";
import SettingsPanel from "./components/SettingsPanel";
import type {
  CanvasItem,
  Conversation,
  ExecuteResponse,
  FreshnessSnapshot,
  PlanResponse,
  Settings,
  StoredMessage,
} from "./types";
import {
  WINDOW_PRESETS,
  errorDetails,
  errorMessage,
  formatWindow,
  resolveWindow,
} from "./utils";
import type { WindowPresetKey } from "./utils";

type EntryStatus =
  | "planning"
  | "planned"
  | "executing"
  | "executed"
  | "rejected"
  | "error";

interface Entry {
  id: string;
  question: string;
  status: EntryStatus;
  fromTs: string;
  toTs: string;
  // The conversation this live turn belongs to. A question asked before a chat
  // is created is planned stateless and keeps a null id.
  conversationId: string | null;
  plan?: PlanResponse;
  editedQuery: string;
  feedback: string;
  result?: ExecuteResponse;
  error?: string;
  errorDetails?: Record<string, unknown>;
}

interface Toast {
  message: string;
  kind: "ok" | "error" | "info";
}

const EXAMPLES = [
  "How many failed transactions in the last hour?",
  "Break down successful volume by receiving partner today",
  "Show the latest failed transactions for MTN Uganda",
];

function newId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `entry-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export default function App() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [settingsError, setSettingsError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [models, setModels] = useState<string[]>([]);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [toast, setToast] = useState<Toast | null>(null);

  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeConversationId, setActiveConversationId] = useState<string | null>(
    null,
  );
  const [historyMessages, setHistoryMessages] = useState<StoredMessage[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);

  const [freshness, setFreshness] = useState<FreshnessSnapshot | null>(null);
  const [freshnessLoading, setFreshnessLoading] = useState(false);
  const [liveMode, setLiveMode] = useState(false);

  const [canvasItems, setCanvasItems] = useState<CanvasItem[]>([]);
  const [canvasOpen, setCanvasOpen] = useState(true);
  const [canvasLoading, setCanvasLoading] = useState(false);

  const [question, setQuestion] = useState("");
  const [windowPreset, setWindowPreset] = useState<WindowPresetKey>("24h");
  const [customFrom, setCustomFrom] = useState("");
  const [customTo, setCustomTo] = useState("");
  const [entries, setEntries] = useState<Entry[]>([]);

  const busy = entries.some(
    (entry) => entry.status === "planning" || entry.status === "executing",
  );

  function showToast(message: string, kind: Toast["kind"]) {
    setToast({ message, kind });
    window.setTimeout(() => setToast(null), 4500);
  }

  async function loadSettings() {
    try {
      const loaded = await api.getSettings();
      setSettings(loaded);
      setSettingsError(null);
    } catch (error) {
      setSettingsError(errorMessage(error));
    } finally {
      setLoading(false);
    }
  }

  async function refreshModels() {
    try {
      const payload = await api.getModels();
      setModels(payload.models);
    } catch {
      setModels([]);
    }
  }

  async function loadConversations() {
    try {
      const payload = await api.listConversations();
      setConversations(payload.conversations);
    } catch {
      setConversations([]);
    }
  }

  async function loadCanvas(conversationId: string | null) {
    if (!conversationId) {
      setCanvasItems([]);
      return;
    }
    setCanvasLoading(true);
    try {
      const payload = await api.listCanvas(conversationId);
      setCanvasItems(payload.items);
    } catch {
      setCanvasItems([]);
    } finally {
      setCanvasLoading(false);
    }
  }

  async function loadFreshness(refresh = false) {
    setFreshnessLoading(true);
    try {
      setFreshness(await api.getFreshness(refresh));
    } catch {
      setFreshness(null);
    } finally {
      setFreshnessLoading(false);
    }
  }

  useEffect(() => {
    void loadSettings();
    void refreshModels();
    void loadConversations();
  }, []);

  // Live mode polls the cheap freshness endpoint; it never re-executes a
  // query, so HITL approval is never bypassed by a background refresh.
  useEffect(() => {
    if (!liveMode) return;
    void loadFreshness(true);
    const timer = window.setInterval(() => void loadFreshness(), 30_000);
    return () => window.clearInterval(timer);
  }, [liveMode]);

  const windowPreview = useMemo(() => {
    try {
      const window = resolveWindow(windowPreset, customFrom, customTo);
      return formatWindow(window.from, window.to);
    } catch (error) {
      return errorMessage(error);
    }
  }, [windowPreset, customFrom, customTo]);

  function patchEntry(id: string, patch: Partial<Entry>) {
    setEntries((prev) =>
      prev.map((entry) => (entry.id === id ? { ...entry, ...patch } : entry)),
    );
  }

  // ── conversation navigation ─────────────────────────────────────────────

  async function selectConversation(conversationId: string) {
    if (busy || conversationId === activeConversationId) return;
    setActiveConversationId(conversationId);
    setEntries([]);
    setHistoryLoading(true);
    void loadCanvas(conversationId);
    try {
      const payload = await api.getConversation(conversationId);
      setHistoryMessages(payload.messages);
    } catch (error) {
      showToast(errorMessage(error), "error");
      setHistoryMessages([]);
    } finally {
      setHistoryLoading(false);
    }
  }

  function newChat() {
    if (busy) return;
    setActiveConversationId(null);
    setHistoryMessages([]);
    setEntries([]);
    setCanvasItems([]);
    setQuestion("");
  }

  async function deleteActiveConversation() {
    if (!activeConversationId || busy) return;
    const conversationId = activeConversationId;
    try {
      await api.deleteConversation(conversationId);
      showToast("Conversation deleted.", "ok");
      setActiveConversationId(null);
      setHistoryMessages([]);
      setEntries([]);
      setCanvasItems([]);
      await loadConversations();
    } catch (error) {
      showToast(errorMessage(error), "error");
    }
  }

  async function ensureConversation(title: string): Promise<string | null> {
    if (activeConversationId) return activeConversationId;
    try {
      const payload = await api.createConversation(
        title.slice(0, 80) || "New conversation",
      );
      setActiveConversationId(payload.conversation.id);
      void loadCanvas(payload.conversation.id);
      await loadConversations();
      return payload.conversation.id;
    } catch (error) {
      showToast(errorMessage(error), "error");
      return null;
    }
  }

  // ── planning / execution ────────────────────────────────────────────────

  async function runPlan(
    id: string,
    questionText: string,
    fromTs: string,
    toTs: string,
    feedback: string,
    conversationId: string | null,
    replaceMessageId: number | null = null,
  ) {
    patchEntry(id, {
      status: "planning",
      fromTs,
      toTs,
      error: undefined,
      errorDetails: undefined,
    });
    try {
      const plan = await api.planQuery({
        question: questionText,
        from_ts: fromTs,
        to_ts: toTs,
        dialect: settings?.dialect ?? "auto",
        feedback: feedback || null,
        conversation_id: conversationId,
        replace_message_id: replaceMessageId,
      });
      patchEntry(id, {
        status: "planned",
        plan,
        editedQuery: plan.query_text,
        error: undefined,
        errorDetails: undefined,
      });
      void loadConversations();
    } catch (error) {
      patchEntry(id, {
        status: "error",
        error: errorMessage(error),
        errorDetails: errorDetails(error),
      });
    }
  }

  async function submitQuestion() {
    const text = question.trim();
    if (!text || busy || !settings) return;
    let window;
    try {
      window = resolveWindow(windowPreset, customFrom, customTo);
    } catch (error) {
      showToast(errorMessage(error), "error");
      return;
    }
    // Create the chat on the first question so every turn has durable context.
    // If creation fails the turn is still planned statelessly.
    const conversationId = await ensureConversation(text);
    const entry: Entry = {
      id: newId(),
      question: text,
      status: "planning",
      fromTs: window.from,
      toTs: window.to,
      conversationId,
      editedQuery: "",
      feedback: "",
    };
    setEntries((prev) => [...prev, entry]);
    setQuestion("");
    await runPlan(entry.id, text, window.from, window.to, "", conversationId);
  }

  async function submitLookup(value: string, field: string | null) {
    if (busy || !settings) return;
    let window;
    try {
      window = resolveWindow(windowPreset, customFrom, customTo);
    } catch (error) {
      showToast(errorMessage(error), "error");
      return;
    }
    const conversationId = await ensureConversation(`Lookup: ${value.slice(0, 60)}`);
    const plan = await api.createLookupPlan({
      value,
      field,
      from_ts: window.from,
      to_ts: window.to,
      conversation_id: conversationId,
    });
    const entry: Entry = {
      id: newId(),
      question: plan.question,
      status: "planned",
      fromTs: window.from,
      toTs: window.to,
      conversationId,
      plan,
      editedQuery: plan.query_text,
      feedback: "",
    };
    setEntries((prev) => [...prev, entry]);
    void loadConversations();
    showToast(
      `Lookup planned on ${plan.intent_summary}. Review and approve to execute.`,
      "info",
    );
  }

  async function retryEntry(entry: Entry) {
    await runPlan(
      entry.id,
      entry.question,
      entry.fromTs,
      entry.toTs,
      entry.feedback,
      entry.conversationId,
    );
  }

  async function regenerateEntry(entry: Entry) {
    if (!entry.plan) return;
    // The API removes the selected turn and everything after it before
    // re-planning, so mirror that in the live feed for a consistent view.
    const index = entries.findIndex((item) => item.id === entry.id);
    setEntries((prev) => prev.slice(0, index + 1));
    await runPlan(
      entry.id,
      entry.plan.question,
      entry.fromTs || entry.plan.from_ts,
      entry.toTs || entry.plan.to_ts,
      entry.feedback,
      entry.conversationId,
      entry.plan.user_message_id,
    );
  }

  async function approveEntry(entry: Entry) {
    const plan = entry.plan;
    if (!plan) return;
    const edited =
      entry.editedQuery.trim() === plan.query_text.trim()
        ? null
        : entry.editedQuery;
    patchEntry(entry.id, {
      status: "executing",
      error: undefined,
      errorDetails: undefined,
    });
    try {
      const result = await api.executePlan({
        plan_id: plan.plan_id,
        query_hash: plan.query_hash,
        approved: true,
        edited_query: edited,
        interpret: true,
      });
      patchEntry(entry.id, {
        status: "executed",
        result,
        plan: {
          ...plan,
          query_hash: result.query_hash,
          query_text: result.query_text,
          ready: true,
        },
        error: undefined,
        errorDetails: undefined,
      });
      void loadConversations();
      showToast(`Executed as run #${result.run_id ?? "—"}.`, "ok");
    } catch (error) {
      const details = errorDetails(error);
      const hashMismatch =
        error instanceof api.ApiError &&
        error.status === 409 &&
        typeof details.expected_hash === "string";
      patchEntry(entry.id, {
        status: "planned",
        // Keep this plan's hash. Adopting a hash supplied in an error response
        // would let the browser approve a query the user never reviewed.
        error: hashMismatch
          ? "The plan changed on the server and the approved hash no longer matches. Regenerate the query and review it before approving again."
          : errorMessage(error),
        errorDetails: details,
      });
      showToast("Execution blocked — review the message.", "error");
    }
  }

  // ── persistent canvas ────────────────────────────────────────────────────

  async function pinResult(entry: Entry) {
    if (!entry.result || !entry.conversationId) return;
    try {
      const payload = await api.pinCanvasItem({
        ...buildCanvasCard(entry.result, entry.question),
        conversation_id: entry.conversationId,
      });
      setCanvasItems((prev) => [...prev, payload.item]);
      setCanvasOpen(true);
      showToast("Pinned to canvas.", "ok");
    } catch (error) {
      showToast(errorMessage(error), "error");
    }
  }

  async function unpinResult(item: CanvasItem) {
    try {
      await api.unpinCanvasItem(item.conversation_id, item.id);
      setCanvasItems((prev) => prev.filter((candidate) => candidate.id !== item.id));
      showToast("Removed from canvas.", "info");
    } catch (error) {
      showToast(errorMessage(error), "error");
    }
  }

  async function clearCanvasItems() {
    if (!activeConversationId) return;
    try {
      await api.clearCanvas(activeConversationId);
      setCanvasItems([]);
      showToast("Canvas cleared.", "info");
    } catch (error) {
      showToast(errorMessage(error), "error");
    }
  }

  function onComposerKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void submitQuestion();
    }
  }

  if (loading) {
    return (
      <div className="fullscreen">
        <span className="spinner large" />
        <p>Starting QueryLens…</p>
      </div>
    );
  }

  if (!settings) {
    return (
      <div className="fullscreen">
        <h1>QueryLens</h1>
        <p>{settingsError ?? "Cannot reach the QueryLens API."}</p>
        <p className="muted small">
          Start the API with <code>python -m querylens.api</code>, then retry.
        </p>
        <button className="btn primary" onClick={() => void loadSettings()}>
          Retry
        </button>
      </div>
    );
  }

  const activeConversation = conversations.find(
    (item) => item.id === activeConversationId,
  );

  return (
    <div className="app">
      <header className="header">
        <div className="brand">
          <div className="logo">QL</div>
          <div>
            <h1>QueryLens</h1>
            <p>Natural language → Elasticsearch, human-approved</p>
          </div>
        </div>
        <div className="header-right">
          <div className="chips">
            <span className={settings.es_connected ? "chip chip-ok" : "chip"}>
              {settings.es_connected
                ? `ES ${settings.es_version}`
                : "ES offline"}
            </span>
            <span className={settings.model ? "chip" : "chip chip-warn"}>
              {settings.model || "no model"}
            </span>
            <span className="chip">{settings.dialect.toUpperCase()}</span>
            {settings.es_connected && (
              <span
                className={
                  settings.esql_available ? "chip chip-ok" : "chip chip-warn"
                }
              >
                {settings.esql_available ? "ES|QL" : "DSL only"}
              </span>
            )}
          </div>
          <FreshnessBadge
            snapshot={freshness}
            loading={freshnessLoading}
            live={liveMode}
            onToggleLive={() => setLiveMode((current) => !current)}
            onRefresh={() => void loadFreshness(true)}
          />
          <button className="btn" onClick={() => setSettingsOpen(true)}>
            Settings
          </button>
        </div>
      </header>

      <div className="conversation-bar">
        <button className="btn small" onClick={newChat} disabled={busy}>
          + New chat
        </button>
        <div className="conversation-list">
          {conversations.length === 0 && (
            <span className="conversation-empty">No saved chats yet</span>
          )}
          {conversations.map((conversation) => (
            <button
              key={conversation.id}
              className={
                conversation.id === activeConversationId
                  ? "conversation-item active"
                  : "conversation-item"
              }
              onClick={() => void selectConversation(conversation.id)}
              disabled={busy}
              title={conversation.title}
            >
              <span className="conversation-title">{conversation.title}</span>
              <span className="conversation-count">
                {conversation.message_count}
              </span>
            </button>
          ))}
        </div>
        {activeConversation && (
          <button
            className="btn small ghost conversation-delete"
            onClick={() => void deleteActiveConversation()}
            disabled={busy}
          >
            Delete chat
          </button>
        )}
      </div>

      {(!settings.es_connected || !settings.model) && (
        <div className="banner">
          {!settings.model && (
            <span>
              Select an Ollama model in <strong>Settings</strong> before
              planning.{" "}
            </span>
          )}
          {!settings.es_connected && (
            <span>
              Connect Elasticsearch to execute. Planning and validation work
              without a connection.
            </span>
          )}
        </div>
      )}

      {(freshness?.status === "stale" || freshness?.status === "aging") && (
        <div className="banner banner-stale">
          <strong>{freshness.status === "stale" ? "Stale data" : "Aging data"}</strong>
          {" — "}
          {freshness.message} Results may not reflect recent activity. Enable
          Live to keep this badge updated.
        </div>
      )}

      <main className="main">
        <div className={`workspace ${canvasOpen ? "canvas-open" : ""}`}>
          <div className="feed">
          {historyLoading && (
            <div className="card planning">
              <span className="spinner" />
              <div>
                <strong>Loading conversation…</strong>
              </div>
            </div>
          )}

          {!historyLoading &&
            historyMessages.map((message) => (
              <HistoryCard key={message.id} message={message} />
            ))}

          {entries.length === 0 &&
            historyMessages.length === 0 &&
            !historyLoading && (
              <div className="empty">
                <div className="empty-icon">⌕</div>
                <h2>Ask a question about your live data</h2>
                <p>
                  QueryLens plans the query, runs deterministic checks and the
                  Evaluator, then waits for your approval before anything
                  touches Elasticsearch.
                </p>
                <div className="examples">
                  {EXAMPLES.map((example) => (
                    <button
                      className="example"
                      key={example}
                      onClick={() => setQuestion(example)}
                    >
                      {example}
                    </button>
                  ))}
                </div>
              </div>
            )}

          {entries.map((entry) => (
            <div className="entry" key={entry.id}>
              <div className="bubble-user">
                <div className="bubble-question">{entry.question}</div>
                <div className="bubble-meta">
                  {formatWindow(entry.fromTs, entry.toTs)}
                </div>
              </div>

              {entry.status === "planning" && (
                <div className="card planning">
                  <span className="spinner" />
                  <div>
                    <strong>Planning…</strong>
                    <p className="muted small">
                      Extracting intent, generating the query, and running
                      deterministic checks plus the Evaluator. Local models can
                      take a minute.
                    </p>
                  </div>
                </div>
              )}

              {entry.status === "error" && (
                <div className="card error-card">
                  <div className="eyebrow">Planning failed</div>
                  <h3>No query was generated</h3>
                  <p>{entry.error}</p>
                  {entry.errorDetails &&
                    Object.keys(entry.errorDetails).length > 0 && (
                      <details className="details-block">
                        <summary>Details</summary>
                        <pre>{JSON.stringify(entry.errorDetails, null, 2)}</pre>
                      </details>
                    )}
                  <div className="actions">
                    <button
                      className="btn primary"
                      onClick={() => void retryEntry(entry)}
                      disabled={busy}
                    >
                      Retry planning
                    </button>
                    <button
                      className="btn ghost"
                      onClick={() => patchEntry(entry.id, { status: "rejected" })}
                    >
                      Dismiss
                    </button>
                  </div>
                </div>
              )}

              {(entry.status === "planned" || entry.status === "executing") &&
                entry.plan && (
                  <PlanCard
                    plan={entry.plan}
                    editedQuery={entry.editedQuery}
                    feedback={entry.feedback}
                    busy={entry.status === "executing" || busy}
                    esConnected={settings.es_connected}
                    error={entry.error}
                    errorDetails={entry.errorDetails}
                    onEditedQueryChange={(value) =>
                      patchEntry(entry.id, {
                        editedQuery: value,
                        error: undefined,
                        errorDetails: undefined,
                      })
                    }
                    onFeedbackChange={(value) =>
                      patchEntry(entry.id, { feedback: value })
                    }
                    onApprove={() => void approveEntry(entry)}
                    onRegenerate={() => void regenerateEntry(entry)}
                    onReject={() =>
                      patchEntry(entry.id, { status: "rejected" })
                    }
                  />
                )}

              {entry.status === "executed" && entry.result && (
                <ResultCard
                  result={entry.result}
                  onToast={showToast}
                  canPin={Boolean(entry.conversationId)}
                  onPin={() => void pinResult(entry)}
                />
              )}

              {entry.status === "rejected" && (
                <div className="notice small">
                  Rejected — nothing was executed.
                </div>
              )}
            </div>
          ))}
          </div>

          <CanvasPanel
            items={canvasItems}
            loading={canvasLoading}
            open={canvasOpen}
            onToggle={() => setCanvasOpen((current) => !current)}
            onUnpin={(item) => void unpinResult(item)}
            onClear={() => void clearCanvasItems()}
          />
        </div>

        <div className="composer-wrap">
          <LookupBar
            disabled={busy || !settings.model}
            onLookup={(value, field) => submitLookup(value, field)}
          />
          <form
            className="composer"
            onSubmit={(event) => {
              event.preventDefault();
              void submitQuestion();
            }}
          >
            <div className="composer-controls">
              <label className="inline-field">
                <span>Window</span>
                <select
                  value={windowPreset}
                  onChange={(event) =>
                    setWindowPreset(event.target.value as WindowPresetKey)
                  }
                >
                  {WINDOW_PRESETS.map((preset) => (
                    <option key={preset.key} value={preset.key}>
                      {preset.label}
                    </option>
                  ))}
                </select>
              </label>
              {windowPreset === "custom" && (
                <>
                  <label className="inline-field">
                    <span>From</span>
                    <input
                      type="datetime-local"
                      value={customFrom}
                      onChange={(event) => setCustomFrom(event.target.value)}
                    />
                  </label>
                  <label className="inline-field">
                    <span>To</span>
                    <input
                      type="datetime-local"
                      value={customTo}
                      onChange={(event) => setCustomTo(event.target.value)}
                    />
                  </label>
                </>
              )}
              <span className="window-preview">{windowPreview}</span>
            </div>
            <div className="composer-row">
              <textarea
                rows={3}
                value={question}
                onChange={(event) => setQuestion(event.target.value)}
                onKeyDown={onComposerKeyDown}
                placeholder="Ask about your transaction data…  (Enter to plan, Shift+Enter for a new line)"
              />
              <button
                className="btn primary plan-button"
                type="submit"
                disabled={busy || !question.trim() || !settings.model}
              >
                {busy ? "Working…" : "Plan query"}
              </button>
            </div>
            <p className="composer-hint">
              Plans are always shown for approval. Nothing executes until you
              approve the exact query hash.
            </p>
          </form>
        </div>
      </main>

      <footer className="app-footer">
        Crafted by{" "}
        <a
          href="https://www.linkedin.com/in/souvik-das-6ba904a2/"
          target="_blank"
          rel="noopener noreferrer"
          className="app-footer-link"
        >
          Souvik Das
        </a>
      </footer>

      <SettingsPanel
        open={settingsOpen}
        settings={settings}
        models={models}
        onClose={() => setSettingsOpen(false)}
        onSaved={setSettings}
        onModelsRefresh={refreshModels}
        onToast={showToast}
      />

      {toast && <div className={`toast ${toast.kind}`}>{toast.message}</div>}
    </div>
  );
}
