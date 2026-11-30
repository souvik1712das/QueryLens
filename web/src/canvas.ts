import type { CanvasPoint } from "./types";
import type { ExecuteResponse } from "./types";

const MAX_SERIES_POINTS = 8;

function numeric(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function formatNumber(value: number): string {
  return new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 }).format(
    value,
  );
}

function metaNumber(value: unknown): number | null {
  if (numeric(value) !== null) return numeric(value);
  if (typeof value === "string" && value.trim()) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

/**
 * Derive a small, durable canvas card from an executed result.
 *
 * Only a headline, short answer, and up to eight label/value chart points are
 * returned. Raw Elasticsearch documents are never sent to the API for storage.
 */
export function buildCanvasCard(
  result: ExecuteResponse,
  question: string,
): {
  kind: "kpi" | "chart";
  title: string;
  subtitle: string;
  answer: string;
  headline: string;
  series: CanvasPoint[];
  source_run_id: number | null;
} {
  const records = Array.isArray(result.records) ? result.records : [];
  const sample = records.slice(0, 20);
  const columns = Array.from(
    new Set(records.slice(0, 50).flatMap((row) => Object.keys(row))),
  );
  const labelColumn = columns.find((column) =>
    sample.some((row) => typeof row[column] === "string"),
  );
  const valueColumn = columns.find((column) =>
    sample.some((row) => numeric(row[column]) !== null),
  );

  const series: CanvasPoint[] = [];
  if (labelColumn && valueColumn && labelColumn !== valueColumn) {
    for (const row of records.slice(0, MAX_SERIES_POINTS)) {
      const label = String(row[labelColumn] ?? "").trim().slice(0, 120);
      const value = numeric(row[valueColumn]);
      if (!label || value === null) continue;
      series.push({ label, value });
    }
  }

  const totalHits = metaNumber(
    (result.result_meta ?? {}).total_hits ??
      (result.result_meta ?? {}).totalHits,
  );
  const firstSeriesValue = series.length > 0 ? numeric(series[0].value) : null;
  const headline =
    totalHits !== null
      ? `${formatNumber(totalHits)} hits`
      : firstSeriesValue !== null
        ? formatNumber(firstSeriesValue)
        : "Result";

  return {
    kind: series.length >= 2 ? "chart" : "kpi",
    title: (question || result.question || "Pinned result").slice(0, 120),
    subtitle: (result.intent_summary || "").slice(0, 240),
    answer: (result.answer || "").slice(0, 600),
    headline,
    series,
    source_run_id: result.run_id ?? null,
  };
}
