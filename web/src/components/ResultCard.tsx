import { useMemo, useState } from "react";

import * as api from "../api";
import type { ExecuteResponse } from "../types";
import {
  errorMessage,
  formatTimestamp,
  formatValue,
  riskClass,
} from "../utils";

interface Props {
  result: ExecuteResponse;
  onToast: (message: string, kind: "ok" | "error" | "info") => void;
  canPin?: boolean;
  onPin?: () => void;
}

export default function ResultCard({ result, onToast, canPin, onPin }: Props) {
  const [copied, setCopied] = useState(false);
  const [rating, setRating] = useState<1 | -1 | null>(null);
  const [comment, setComment] = useState("");
  const [sending, setSending] = useState(false);

  const columns = useMemo(() => {
    const names = new Set<string>();
    for (const row of result.records.slice(0, 50)) {
      for (const key of Object.keys(row)) names.add(key);
    }
    return Array.from(names);
  }, [result.records]);

  const rows = result.records.slice(0, 200);
  const truncated = result.records.length > rows.length;

  async function copyAnswer() {
    if (!result.answer) return;
    try {
      await navigator.clipboard.writeText(result.answer);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      onToast("Clipboard is not available in this browser.", "error");
    }
  }

  async function rate(value: 1 | -1) {
    if (rating !== null || sending || result.run_id === null) return;
    setSending(true);
    try {
      await api.sendFeedback(result.run_id, value, comment);
      setRating(value);
      onToast("Feedback recorded.", "ok");
    } catch (error) {
      onToast(errorMessage(error), "error");
    } finally {
      setSending(false);
    }
  }

  const meta = result.result_meta;
  const metaChips: Array<[string, unknown]> = [
    ["run", result.run_id ?? "—"],
    ["total hits", meta.total_hits],
    ["took", meta.took_ms !== undefined ? `${meta.took_ms} ms` : undefined],
    ["rows", meta.rows ?? result.records.length],
    ["returned", meta.returned_hits],
    ["columns", meta.columns],
  ];

  return (
    <div className="card result-card">
      <div className="result-head">
        <div>
          <div className="eyebrow">Result · executed read-only</div>
          <h3>Answer</h3>
        </div>
        <div className="chips">
          {metaChips
            .filter(([, value]) => value !== undefined && value !== null)
            .map(([label, value]) => (
              <span className="chip" key={label}>
                {label}: {String(value)}
              </span>
            ))}
          <span className={riskClass(result.risk.level)}>
            risk: {result.risk.level}
          </span>
        </div>
      </div>

      {result.answer ? (
        <div className="answer">
          <p>{result.answer}</p>
          <button className="btn ghost small" onClick={copyAnswer}>
            {copied ? "Copied" : "Copy answer"}
          </button>
        </div>
      ) : (
        <div className="notice warn">
          Execution succeeded, but no narrative answer was generated.
          {result.interpret_error ? ` ${result.interpret_error}` : ""}
        </div>
      )}

      <div className="intent result-intent">{result.intent_summary}</div>

      {columns.length > 0 && (
        <div className="table-wrap">
          <table className="result-table">
            <thead>
              <tr>
                {columns.map((column) => (
                  <th key={column}>{column}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, index) => (
                <tr key={index}>
                  {columns.map((column) => (
                    <td key={column} title={formatValue(row[column])}>
                      {formatValue(row[column])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {truncated && (
        <p className="muted small">
          Showing the first {rows.length} of {result.records.length} rows.
        </p>
      )}
      {columns.length === 0 && (
        <p className="muted small">
          No tabular rows were returned. The answer above reflects the
          aggregation result.
        </p>
      )}

      <div className="result-foot">
        <div className="result-foot-left">
          {canPin && onPin && (
            <button className="btn small" onClick={onPin}>
              📌 Pin to canvas
            </button>
          )}
          <span className="muted small">
            Executed {formatTimestamp(result.executed_at)} · trace{" "}
            <code>{result.trace_id || "—"}</code> · execute{" "}
            {result.timings.execute_s ?? "—"}s · interpret{" "}
            {result.timings.interpret_s ?? "—"}s
          </span>
        </div>
        <div className="feedback">
          <span className="muted small">Was this useful?</span>
          <button
            className={`icon-button ${rating === 1 ? "selected" : ""}`}
            onClick={() => void rate(1)}
            disabled={rating !== null || sending || result.run_id === null}
            aria-label="Useful"
          >
            👍
          </button>
          <button
            className={`icon-button ${rating === -1 ? "selected" : ""}`}
            onClick={() => void rate(-1)}
            disabled={rating !== null || sending || result.run_id === null}
            aria-label="Not useful"
          >
            👎
          </button>
          {rating === null && (
            <input
              className="feedback-comment"
              value={comment}
              onChange={(event) => setComment(event.target.value)}
              placeholder="Optional comment"
            />
          )}
          {rating !== null && <span className="small muted">Thanks.</span>}
        </div>
      </div>

      <details className="details-block">
        <summary>Executed query</summary>
        <pre>{result.query_text}</pre>
      </details>
      <details className="details-block">
        <summary>Raw Elasticsearch response</summary>
        <pre>{JSON.stringify(result.raw, null, 2)}</pre>
      </details>
    </div>
  );
}
