import type { FreshnessSnapshot } from "../types";

interface Props {
  snapshot: FreshnessSnapshot | null;
  loading: boolean;
  live: boolean;
  onToggleLive: () => void;
  onRefresh: () => void;
}

const STATUS_LABELS: Record<FreshnessSnapshot["status"], string> = {
  fresh: "Fresh",
  aging: "Aging",
  stale: "Stale",
  unknown: "No data",
  unavailable: "Unavailable",
};

function formatAge(seconds: number | null): string {
  if (seconds === null) return "—";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const minutes = seconds / 60;
  if (minutes < 60) return `${Math.round(minutes)}m`;
  const hours = minutes / 60;
  if (hours < 24) return `${hours.toFixed(1)}h`;
  return `${(hours / 24).toFixed(1)}d`;
}

function formatCheckedAt(value: string): string {
  try {
    return new Date(value).toLocaleTimeString();
  } catch {
    return value;
  }
}

/** Compact live-data badge: freshness status, age, ingest rate, and controls. */
export default function FreshnessBadge({
  snapshot,
  loading,
  live,
  onToggleLive,
  onRefresh,
}: Props) {
  const status = snapshot?.status ?? "unavailable";
  const chipClass =
    status === "fresh"
      ? "chip chip-ok"
      : status === "aging"
        ? "chip chip-warn"
        : status === "stale" || status === "unavailable"
          ? "chip chip-err"
          : "chip";

  const title = snapshot
    ? [
        STATUS_LABELS[status],
        `Newest: ${snapshot.newest_at ? new Date(snapshot.newest_at).toLocaleString() : "—"}`,
        `Age: ${formatAge(snapshot.age_seconds)}`,
        `Docs last 5m: ${snapshot.docs_last_5m}`,
        `Docs last 1h: ${snapshot.docs_last_1h}`,
        `Rate: ${snapshot.rate_per_minute}/min`,
        `Checked: ${formatCheckedAt(snapshot.checked_at)}`,
        snapshot.message,
      ].join("\n")
    : "Connect to Elasticsearch to check data freshness.";

  return (
    <div className="freshness-badge" title={title}>
      <span className={chipClass}>
        {loading && !snapshot ? "Checking…" : STATUS_LABELS[status]}
      </span>
      {snapshot && snapshot.status !== "unavailable" && (
        <>
          <span className="freshness-stat">
            {formatAge(snapshot.age_seconds)} old
          </span>
          <span className="freshness-stat">
            {snapshot.rate_per_minute}/min
          </span>
        </>
      )}
      <button
        className={`btn small ${live ? "primary" : "ghost"}`}
        onClick={onToggleLive}
        title="Poll freshness every 30 seconds"
      >
        {live ? "● Live" : "○ Live"}
      </button>
      <button
        className="btn small ghost"
        onClick={onRefresh}
        disabled={loading}
        title="Refresh freshness now"
      >
        {loading ? "…" : "↻"}
      </button>
    </div>
  );
}
