import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import * as api from "../api";
import { errorMessage } from "../utils";
import type { LookupCandidate } from "../types";

interface Props {
  disabled: boolean;
  onLookup: (value: string, field: string | null) => Promise<void>;
}

const KIND_LABELS: Record<string, string> = {
  email: "Email address",
  phone: "Phone / MSISDN",
  uuid: "UUID",
  numeric_id: "Numeric ID",
  code: "Reference code",
  text: "Text value",
};

/**
 * Entity quick-lookup bar. Field detection is driven by the API (deterministic,
 * mapping-based), and the returned plan follows the same HITL approval flow as
 * any generated query.
 */
export default function LookupBar({ disabled, onLookup }: Props) {
  const [value, setValue] = useState("");
  const [candidates, setCandidates] = useState<LookupCandidate[]>([]);
  const [selectedField, setSelectedField] = useState("");
  const [kind, setKind] = useState("");
  const [suggesting, setSuggesting] = useState(false);
  const [planning, setPlanning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const requestId = useRef(0);

  useEffect(() => {
    const trimmed = value.trim();
    if (!trimmed) {
      setCandidates([]);
      setSelectedField("");
      setKind("");
      setError(null);
      setSuggesting(false);
      return;
    }
    const id = ++requestId.current;
    const timer = window.setTimeout(() => {
      setSuggesting(true);
      api
        .suggestLookup(trimmed)
        .then((payload) => {
          if (id !== requestId.current) return;
          setCandidates(payload.candidates);
          setKind(payload.kind);
          setSelectedField((current) =>
            payload.candidates.some((candidate) => candidate.field === current)
              ? current
              : (payload.candidates[0]?.field ?? ""),
          );
          setError(null);
        })
        .catch((reason) => {
          if (id !== requestId.current) return;
          setCandidates([]);
          setError(errorMessage(reason));
        })
        .finally(() => {
          if (id === requestId.current) setSuggesting(false);
        });
    }, 250);
    return () => window.clearTimeout(timer);
  }, [value]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = value.trim();
    if (!trimmed || disabled || planning) return;
    setPlanning(true);
    setError(null);
    try {
      await onLookup(trimmed, selectedField || null);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setPlanning(false);
    }
  }

  const top = candidates[0];

  return (
    <form className="lookup-bar" onSubmit={(event) => void submit(event)}>
      <div className="lookup-row">
        <span className="lookup-icon" aria-hidden="true">
          ⌕
        </span>
        <label className="lookup-field">
          <span>Quick lookup</span>
          <input
            value={value}
            onChange={(event) => setValue(event.target.value)}
            placeholder="Paste a transaction ID, MSISDN, email, or account number"
            maxLength={200}
            disabled={disabled}
          />
        </label>
        <label className="lookup-field lookup-field-select">
          <span>Field</span>
          <select
            value={selectedField}
            onChange={(event) => setSelectedField(event.target.value)}
            disabled={disabled || candidates.length === 0}
          >
            {candidates.length === 0 && <option value="">Auto-detect</option>}
            {candidates.map((candidate) => (
              <option key={candidate.field} value={candidate.field}>
                {candidate.field} ({Math.round(candidate.confidence * 100)}%)
              </option>
            ))}
          </select>
        </label>
        <button
          className="btn primary lookup-button"
          type="submit"
          disabled={disabled || planning || !value.trim()}
        >
          {planning ? "Planning…" : "Look up documents"}
        </button>
      </div>
      <div className="lookup-meta">
        {suggesting && <span className="muted small">Detecting field…</span>}
        {!suggesting && kind && top && (
          <span className="muted small">
            {KIND_LABELS[kind] ?? kind} · best match <code>{top.query_field}</code> —{" "}
            {top.reason}. Returns at most 20 newest documents; approval still
            required.
          </span>
        )}
        {!suggesting && value.trim() && candidates.length === 0 && !error && (
          <span className="muted small">No mapped field detected.</span>
        )}
        {error && <span className="lookup-error">{error}</span>}
      </div>
    </form>
  );
}
