import type { PlanResponse } from "../types";
import {
  evaluatorClass,
  formatTimestamp,
  riskClass,
  severityClass,
} from "../utils";

interface Props {
  plan: PlanResponse;
  editedQuery: string;
  feedback: string;
  busy: boolean;
  esConnected: boolean;
  error?: string;
  errorDetails?: Record<string, unknown>;
  onEditedQueryChange: (value: string) => void;
  onFeedbackChange: (value: string) => void;
  onApprove: () => void;
  onRegenerate: () => void;
  onReject: () => void;
}

export default function PlanCard({
  plan,
  editedQuery,
  feedback,
  busy,
  esConnected,
  error,
  errorDetails,
  onEditedQueryChange,
  onFeedbackChange,
  onApprove,
  onRegenerate,
  onReject,
}: Props) {
  const evaluator = evaluatorClass(plan);
  const edited = editedQuery.trim() !== plan.query_text.trim();
  const canApprove = esConnected && (plan.ready || edited);
  const hasErrorDetails =
    errorDetails && Object.keys(errorDetails).length > 0;

  return (
    <div className="card plan-card">
      <div className="plan-head">
        <div>
          <div className="eyebrow">Plan · human approval required</div>
          <h3>What I understood</h3>
        </div>
        <div className="chips">
          <span className="chip chip-info">{plan.dialect.toUpperCase()}</span>
          <span className="chip">{plan.attempts} attempt(s)</span>
          <span className="chip">{plan.elapsed_s.toFixed(2)}s</span>
          <span className={evaluator.className}>{evaluator.label}</span>
          <span className={riskClass(plan.risk.level)}>
            risk: {plan.risk.level}
          </span>
        </div>
      </div>

      <div className="intent">{plan.intent_summary}</div>
      <p className="muted small">{plan.dialect_reason}</p>

      {plan.original_question && plan.original_question !== plan.question && (
        <div className="notice info">
          <strong>Follow-up resolved from conversation history</strong>
          <p>
            Interpreted “{plan.original_question}” as “{plan.question}”.
          </p>
          {plan.rewrite?.reason && (
            <p className="muted small">{plan.rewrite.reason}</p>
          )}
        </div>
      )}

      {plan.risk.reasons.length > 0 && (
        <div className="notice warn">
          <strong>Risk signals</strong>
          <ul>
            {plan.risk.reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        </div>
      )}

      {plan.evaluator.error && (
        <div className="notice info">{plan.evaluator.error}</div>
      )}
      {plan.evaluator.clarification_needed && (
        <div className="notice info">
          <strong>Clarification suggested</strong>
          <p>{plan.evaluator.clarification_needed}</p>
        </div>
      )}

      {plan.evaluator.issues.length > 0 && (
        <div className="findings">
          <div className="findings-title">
            Evaluator findings ({plan.evaluator.blocker_count} blocker,{" "}
            {plan.evaluator.warning_count} warning)
          </div>
          <ul className="issue-list">
            {plan.evaluator.issues.map((issue, index) => (
              <li className={severityClass(issue.severity)} key={`${issue.category}-${index}`}>
                <div className="issue-head">
                  <span className="issue-severity">{issue.severity}</span>
                  <span className="issue-category">{issue.category}</span>
                </div>
                <div>{issue.fix}</div>
                <div className="issue-evidence">
                  Question: {issue.evidence_question || "—"} · Query path:{" "}
                  <code>{issue.evidence_query_path || "—"}</code>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {plan.validation.issues.length > 0 ? (
        <div className="findings">
          <div className="findings-title">Deterministic checks</div>
          <ul className="issue-list">
            {plan.validation.issues.map((issue, index) => (
              <li className={severityClass(issue.severity)} key={`${issue.category}-${index}`}>
                <div className="issue-head">
                  <span className="issue-severity">{issue.severity}</span>
                  <span className="issue-category">{issue.category}</span>
                </div>
                <div>{issue.message}</div>
                {issue.path && <div className="issue-evidence"><code>{issue.path}</code></div>}
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <div className="notice ok small">Deterministic checks passed.</div>
      )}

      {!plan.ready && (
        <div className="notice warn">
          This plan is not ready. Regenerate it, or edit the query below and
          approve — edits are revalidated and re-evaluated before execution.
        </div>
      )}

      {error && (
        <div className="notice error">
          <strong>Blocked</strong>
          <p>{error}</p>
          {hasErrorDetails && (
            <details>
              <summary>Details</summary>
              <pre>{JSON.stringify(errorDetails, null, 2)}</pre>
            </details>
          )}
        </div>
      )}

      <div className="section-title">
        Query — edit before approving if needed
        <span className="muted small">
          {" "}
          · {plan.dialect.toUpperCase()} · hash {plan.query_hash.slice(0, 10)}
        </span>
      </div>
      <textarea
        className="query-editor"
        spellCheck={false}
        value={editedQuery}
        onChange={(event) => onEditedQueryChange(event.target.value)}
        rows={plan.dialect === "esql" ? 8 : 14}
        disabled={busy}
      />

      <div className="plan-footer">
        <label className="field regen">
          <span>Regeneration feedback (optional)</span>
          <input
            value={feedback}
            onChange={(event) => onFeedbackChange(event.target.value)}
            placeholder="e.g. break this down by receiving partner"
            disabled={busy}
          />
        </label>
        <div className="actions">
          <button
            className="btn primary"
            onClick={onApprove}
            disabled={busy || !canApprove}
          >
            {busy ? "Please wait…" : "Approve & execute"}
          </button>
          <button className="btn" onClick={onRegenerate} disabled={busy}>
            Regenerate
          </button>
          <button className="btn ghost" onClick={onReject} disabled={busy}>
            Reject
          </button>
        </div>
      </div>

      {!esConnected && (
        <p className="muted small">
          Connect Elasticsearch in settings to execute. Planning works without a
          connection.
        </p>
      )}
      <p className="muted small">
        Expires {formatTimestamp(plan.expires_at)} · trace{" "}
        <code>{plan.trace_id || "—"}</code>
        {plan.notes ? ` · ${plan.notes}` : ""}
      </p>
    </div>
  );
}
