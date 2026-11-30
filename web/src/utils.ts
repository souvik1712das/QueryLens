import { ApiError } from "./api";

export const WINDOW_PRESETS = [
  { key: "15m", label: "15 min", ms: 15 * 60_000 },
  { key: "1h", label: "1 hour", ms: 60 * 60_000 },
  { key: "6h", label: "6 hours", ms: 6 * 60 * 60_000 },
  { key: "24h", label: "24 hours", ms: 24 * 60 * 60_000 },
  { key: "7d", label: "7 days", ms: 7 * 24 * 60 * 60_000 },
  { key: "custom", label: "Custom", ms: 0 },
] as const;

export type WindowPresetKey = (typeof WINDOW_PRESETS)[number]["key"];

export function resolveWindow(
  preset: WindowPresetKey,
  customFrom: string,
  customTo: string,
): { from: string; to: string } {
  if (preset === "custom") {
    if (!customFrom || !customTo) {
      throw new Error("Choose both custom timestamps.");
    }
    const from = new Date(customFrom);
    const to = new Date(customTo);
    if (Number.isNaN(from.getTime()) || Number.isNaN(to.getTime())) {
      throw new Error("Custom timestamps are not valid dates.");
    }
    if (from >= to) {
      throw new Error("The custom start must be earlier than the end.");
    }
    return { from: from.toISOString(), to: to.toISOString() };
  }
  const match = WINDOW_PRESETS.find((item) => item.key === preset);
  const span = match ? match.ms : 24 * 60 * 60_000;
  const to = new Date();
  const from = new Date(to.getTime() - span);
  return { from: from.toISOString(), to: to.toISOString() };
}

export function formatTimestamp(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatWindow(from: string, to: string): string {
  return `${formatTimestamp(from)} → ${formatTimestamp(to)}`;
}

export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return String(error);
}

export function errorDetails(error: unknown): Record<string, unknown> {
  if (error instanceof ApiError) return error.details;
  return {};
}

export function severityClass(severity: string): string {
  return severity === "blocker" ? "issue blocker" : "issue warning";
}

export function riskClass(level: string): string {
  if (level === "high") return "chip chip-err";
  if (level === "medium") return "chip chip-warn";
  return "chip chip-ok";
}

export function evaluatorClass(plan: {
  evaluator: { blocker_count: number; warning_count: number };
}): { className: string; label: string } {
  if (plan.evaluator.blocker_count > 0) {
    return {
      className: "chip chip-err",
      label: `Evaluator: ${plan.evaluator.blocker_count} blocker(s)`,
    };
  }
  if (plan.evaluator.warning_count > 0) {
    return {
      className: "chip chip-warn",
      label: `Evaluator: ${plan.evaluator.warning_count} warning(s)`,
    };
  }
  return { className: "chip chip-ok", label: "Evaluator passed" };
}
