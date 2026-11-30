import { useEffect, useState } from "react";

import * as api from "../api";
import type {
  AuthMode,
  DialectName,
  DiscoverResponse,
  Preset,
  Settings,
  SettingsUpdate,
} from "../types";
import { errorMessage } from "../utils";

interface FormState {
  provider_url: string;
  model: string;
  es_host: string;
  es_user: string;
  es_password: string;
  es_api_key: string;
  es_verify_tls: boolean;
  index: string;
  time_field: string;
  domain: string;
  mapping: string;
  dialect: DialectName;
}

interface Props {
  open: boolean;
  settings: Settings;
  models: string[];
  onClose: () => void;
  onSaved: (settings: Settings) => void;
  onModelsRefresh: () => Promise<void>;
  onToast: (message: string, kind: "ok" | "error" | "info") => void;
}

function toForm(settings: Settings): FormState {
  return {
    provider_url: settings.provider_url,
    model: settings.model,
    es_host: settings.es_host,
    es_user: settings.es_user,
    es_password: "",
    es_api_key: "",
    es_verify_tls: settings.es_verify_tls,
    index: settings.index,
    time_field: settings.time_field,
    domain: settings.domain,
    mapping: settings.mapping,
    dialect: settings.dialect,
  };
}

export default function SettingsPanel({
  open,
  settings,
  models,
  onClose,
  onSaved,
  onModelsRefresh,
  onToast,
}: Props) {
  const [form, setForm] = useState<FormState>(() => toForm(settings));
  const [authMode, setAuthMode] = useState<AuthMode>(
    settings.es_api_key_set ? "api_key" : "basic",
  );
  const [busy, setBusy] = useState<string | null>(null);
  const [presets, setPresets] = useState<Preset[]>([]);
  const [discovery, setDiscovery] = useState<DiscoverResponse | null>(null);

  useEffect(() => {
    setForm(toForm(settings));
    setAuthMode(settings.es_api_key_set ? "api_key" : "basic");
  }, [settings]);

  useEffect(() => {
    api
      .getPresets()
      .then((payload) => setPresets(payload.presets))
      .catch(() => setPresets([]));
  }, []);

  function setField<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((prev) => ({ ...prev, [key]: value }));
  }

  function payload(): SettingsUpdate {
    const body: SettingsUpdate = {
      provider_url: form.provider_url.trim(),
      model: form.model,
      es_host: form.es_host.trim(),
      es_user: form.es_user,
      es_verify_tls: form.es_verify_tls,
      index: form.index.trim(),
      time_field: form.time_field.trim(),
      domain: form.domain,
      mapping: form.mapping,
      dialect: form.dialect,
    };
    if (authMode === "basic") {
      body.es_api_key = "";
      if (form.es_password) body.es_password = form.es_password;
    } else {
      body.es_password = "";
      if (form.es_api_key) body.es_api_key = form.es_api_key;
    }
    return body;
  }

  async function persist(): Promise<Settings> {
    const updated = await api.updateSettings(payload());
    onSaved(updated);
    setForm((prev) => ({ ...prev, es_password: "", es_api_key: "" }));
    return updated;
  }

  async function runAction(
    key: string,
    action: () => Promise<void>,
    success?: string,
  ) {
    setBusy(key);
    try {
      await action();
      if (success) onToast(success, "ok");
    } catch (error) {
      onToast(errorMessage(error), "error");
    } finally {
      setBusy(null);
    }
  }

  function save() {
    void runAction("save", async () => {
      await persist();
    }, "Settings saved.");
  }

  function testOllama() {
    void runAction(
      "ollama",
      async () => {
        await persist();
        const result = await api.testProvider();
        await onModelsRefresh();
        onToast(
          `Ollama reachable · ${result.models.length} model(s) available`,
          "ok",
        );
      },
    );
  }

  function connectEs() {
    void runAction(
      "es",
      async () => {
        await persist();
        const result = await api.testEs();
        onSaved(await api.getSettings());
        onToast(
          `Connected to Elasticsearch ${result.version}` +
            (result.esql_available ? " · ES|QL available" : ""),
          "ok",
        );
      },
    );
  }

  function discover() {
    void runAction(
      "discover",
      async () => {
        await persist();
        const result = await api.discoverSchema();
        setDiscovery(result);
        onToast(
          `Discovered ${result.counts.date ?? 0} date, ` +
            `${result.counts.keyword ?? 0} keyword, ` +
            `${result.counts.numeric ?? 0} numeric fields.`,
          "ok",
        );
      },
    );
  }

  function applyPreset(key: string) {
    const preset = presets.find((item) => item.key === key);
    if (!preset) return;
    setForm((prev) => ({
      ...prev,
      index: preset.index,
      time_field: preset.time_field,
      domain: preset.domain,
      mapping: preset.mapping,
    }));
    onToast(`Loaded the ${preset.key} preset. Save to apply.`, "info");
  }

  if (!open) return null;

  const modelOptions = [...models];
  if (form.model && !modelOptions.includes(form.model)) {
    modelOptions.unshift(form.model);
  }

  return (
    <div className="settings-overlay" role="dialog" aria-modal="true">
      <div className="settings-backdrop" onClick={onClose} />
      <aside className="settings-panel">
        <div className="settings-head">
          <div>
            <h2>Settings</h2>
            <p>Runtime configuration for this local session.</p>
          </div>
          <button className="icon-button" onClick={onClose} aria-label="Close">
            ×
          </button>
        </div>

        <div className="settings-body">
          <section className="settings-section">
            <h3>Ollama</h3>
            <label className="field">
              <span>Base URL</span>
              <input
                value={form.provider_url}
                onChange={(event) => setField("provider_url", event.target.value)}
                placeholder="http://localhost:11434"
              />
            </label>
            <label className="field">
              <span>Model</span>
              <div className="field-row">
                <select
                  value={form.model}
                  onChange={(event) => setField("model", event.target.value)}
                >
                  <option value="">Select a model…</option>
                  {modelOptions.map((model) => (
                    <option key={model} value={model}>
                      {model}
                    </option>
                  ))}
                </select>
                <button
                  className="btn ghost"
                  onClick={() =>
                    void onModelsRefresh().catch(() =>
                      onToast("Cannot list Ollama models.", "error"),
                    )
                  }
                  disabled={busy !== null}
                >
                  Refresh
                </button>
              </div>
            </label>
            <button
              className="btn"
              onClick={testOllama}
              disabled={busy !== null}
            >
              {busy === "ollama" ? "Testing…" : "Save & test Ollama"}
            </button>
          </section>

          <section className="settings-section">
            <h3>Elasticsearch</h3>
            <label className="field">
              <span>Host</span>
              <input
                value={form.es_host}
                onChange={(event) => setField("es_host", event.target.value)}
                placeholder="https://elasticsearch:9200"
              />
            </label>
            <div className="field">
              <span>Authentication</span>
              <div className="segmented">
                <button
                  className={authMode === "basic" ? "active" : ""}
                  onClick={() => setAuthMode("basic")}
                >
                  Basic
                </button>
                <button
                  className={authMode === "api_key" ? "active" : ""}
                  onClick={() => setAuthMode("api_key")}
                >
                  API key
                </button>
              </div>
            </div>
            {authMode === "basic" ? (
              <>
                <label className="field">
                  <span>Username</span>
                  <input
                    value={form.es_user}
                    onChange={(event) => setField("es_user", event.target.value)}
                    autoComplete="username"
                  />
                </label>
                <label className="field">
                  <span>Password</span>
                  <input
                    type="password"
                    value={form.es_password}
                    onChange={(event) =>
                      setField("es_password", event.target.value)
                    }
                    placeholder={
                      settings.es_password_set
                        ? "•••••••• (unchanged)"
                        : "Password"
                    }
                    autoComplete="current-password"
                  />
                </label>
              </>
            ) : (
              <label className="field">
                <span>API key</span>
                <input
                  type="password"
                  value={form.es_api_key}
                  onChange={(event) => setField("es_api_key", event.target.value)}
                  placeholder={
                    settings.es_api_key_set
                      ? "•••••••• (unchanged)"
                      : "Base64 API key"
                  }
                />
              </label>
            )}
            <label className="checkbox">
              <input
                type="checkbox"
                checked={form.es_verify_tls}
                onChange={(event) =>
                  setField("es_verify_tls", event.target.checked)
                }
              />
              Verify TLS certificates
            </label>
            <button className="btn" onClick={connectEs} disabled={busy !== null}>
              {busy === "es" ? "Connecting…" : "Save & connect"}
            </button>
            <p className="muted small">
              {settings.es_connected
                ? `Connected · Elasticsearch ${settings.es_version}` +
                  (settings.esql_available ? " · ES|QL available" : "")
                : "Not connected. Planning uses the configured mapping; execution requires a connection."}
            </p>
          </section>

          <section className="settings-section">
            <h3>Index and planning context</h3>
            {presets.length > 0 && (
              <label className="field">
                <span>Load a preset</span>
                <select
                  defaultValue=""
                  onChange={(event) => {
                    applyPreset(event.target.value);
                    event.target.value = "";
                  }}
                >
                  <option value="">Choose a built-in preset…</option>
                  {presets.map((preset) => (
                    <option key={preset.key} value={preset.key}>
                      {preset.label}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label className="field">
              <span>Index</span>
              <input
                value={form.index}
                onChange={(event) => setField("index", event.target.value)}
              />
            </label>
            <label className="field">
              <span>Primary time field</span>
              <input
                value={form.time_field}
                onChange={(event) => setField("time_field", event.target.value)}
              />
            </label>
            <label className="field">
              <span>Dialect</span>
              <select
                value={form.dialect}
                onChange={(event) =>
                  setField("dialect", event.target.value as DialectName)
                }
              >
                <option value="auto">Auto (ES|QL for analytics when available)</option>
                <option value="esql">ES|QL</option>
                <option value="dsl">DSL</option>
              </select>
            </label>
            <details className="advanced">
              <summary>Domain context and mapping</summary>
              <label className="field">
                <span>Domain context</span>
                <textarea
                  rows={5}
                  value={form.domain}
                  onChange={(event) => setField("domain", event.target.value)}
                />
              </label>
              <label className="field">
                <span>Mapping summary</span>
                <textarea
                  rows={10}
                  value={form.mapping}
                  onChange={(event) => setField("mapping", event.target.value)}
                />
              </label>
            </details>
            <button
              className="btn"
              onClick={discover}
              disabled={busy !== null || !settings.es_connected}
            >
              {busy === "discover" ? "Discovering…" : "Discover schema from cluster"}
            </button>
            {discovery && (
              <div className="discovery">
                <p className="small">
                  <strong>{discovery.index}</strong> · {discovery.source} ·{" "}
                  {discovery.mapping_hash.slice(0, 10)}
                </p>
                <div className="chips">
                  {Object.entries(discovery.counts).map(([name, count]) => (
                    <span className="chip" key={name}>
                      {name}: {count}
                    </span>
                  ))}
                </div>
                <p className="muted small">
                  Discovered fields are used automatically for planning.
                </p>
              </div>
            )}
          </section>
        </div>

        <div className="settings-foot">
          <button className="btn primary" onClick={save} disabled={busy !== null}>
            {busy === "save" ? "Saving…" : "Save settings"}
          </button>
          <p className="muted small">
            Secrets stay in server memory and are never returned by the API.
          </p>
        </div>
      </aside>
    </div>
  );
}
