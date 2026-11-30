import type { StoredMessage } from "../types";

interface Props {
  message: StoredMessage;
}

/**
 * Read-only rendering of a stored conversation turn. Stored messages contain
 * summaries only (no raw Elasticsearch documents), so they are presented as a
 * lightweight transcript rather than a fully interactive plan card.
 */
export default function HistoryCard({ message }: Props) {
  if (message.role === "user") {
    return (
      <div className="bubble-user history-bubble">
        <div className="bubble-question">{message.content}</div>
      </div>
    );
  }

  const meta = message.metadata ?? {};
  const kind = typeof meta.kind === "string" ? meta.kind : "";
  const dialect = typeof meta.dialect === "string" ? meta.dialect : "";
  const verdict =
    typeof meta.evaluator_verdict === "string" ? meta.evaluator_verdict : "";
  const ready = meta.ready === true;
  const runId = typeof meta.run_id === "number" ? meta.run_id : null;

  const chips: string[] = [];
  if (dialect) chips.push(dialect.toUpperCase());
  if (kind === "result") {
    chips.push(`Run #${runId ?? "—"}`);
  } else if (verdict) {
    chips.push(verdict);
  } else {
    chips.push(ready ? "Ready" : "Needs review");
  }

  return (
    <div className="card history-card">
      <div className="eyebrow">
        {kind === "result" ? "Answer" : "Planned query"}
      </div>
      <p className="history-content">{message.content}</p>
      <div className="chips history-chips">
        {chips.map((chip) => (
          <span className="chip" key={chip}>
            {chip}
          </span>
        ))}
      </div>
    </div>
  );
}
