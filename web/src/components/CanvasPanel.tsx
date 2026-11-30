import type { CanvasItem, CanvasPoint } from "../types";
import { formatTimestamp, formatValue } from "../utils";

interface Props {
  items: CanvasItem[];
  loading: boolean;
  open: boolean;
  onToggle: () => void;
  onUnpin: (item: CanvasItem) => void;
  onClear: () => void;
}

function Chart({ series }: { series: CanvasPoint[] }) {
  const values = series
    .map((point) => (typeof point.value === "number" ? Math.abs(point.value) : 0))
    .filter((value) => Number.isFinite(value));
  const max = Math.max(1, ...values);
  return (
    <div className="canvas-bars">
      {series.map((point, index) => {
        const width =
          typeof point.value === "number" && Number.isFinite(point.value)
            ? Math.max(2, (Math.abs(point.value) / max) * 100)
            : 0;
        return (
          <div className="canvas-bar-row" key={`${point.label}-${index}`}>
            <span className="canvas-bar-label" title={point.label}>
              {point.label}
            </span>
            <div className="canvas-bar-track">
              <div
                className="canvas-bar-fill"
                style={{ width: `${width}%` }}
              />
            </div>
            <span className="canvas-bar-value">{formatValue(point.value)}</span>
          </div>
        );
      })}
    </div>
  );
}

/** Persistent per-conversation board of pinned KPIs and mini-charts. */
export default function CanvasPanel({
  items,
  loading,
  open,
  onToggle,
  onUnpin,
  onClear,
}: Props) {
  return (
    <aside className={`canvas-panel ${open ? "open" : "collapsed"}`}>
      <div className="canvas-head">
        <button
          className="canvas-title"
          onClick={onToggle}
          title={open ? "Collapse canvas" : "Expand canvas"}
        >
          <span className="canvas-title-icon" aria-hidden="true">
            {open ? "▾" : "▸"}
          </span>
          Canvas
          <span className="canvas-count">{items.length}</span>
        </button>
        {open && items.length > 0 && (
          <button
            className="btn small ghost"
            onClick={onClear}
            title="Remove all cards from this canvas"
          >
            Clear
          </button>
        )}
      </div>

      {!open && (
        <p className="canvas-collapsed-hint muted small">
          Pinned KPIs and charts for this chat.
        </p>
      )}

      {open && loading && (
        <div className="canvas-empty">
          <span className="spinner" />
          <span className="muted small">Loading canvas…</span>
        </div>
      )}

      {open && !loading && items.length === 0 && (
        <div className="canvas-empty">
          <div className="canvas-empty-icon" aria-hidden="true">
            ⊞
          </div>
          <strong>Nothing pinned yet</strong>
          <p className="muted small">
            After an approved query executes, choose <em>Pin to canvas</em> to
            keep its headline and chart here. Cards stay with this chat across
            questions and reloads.
          </p>
        </div>
      )}

      {open &&
        !loading &&
        items.map((item) => (
          <article className="canvas-card" key={item.id}>
            <div className="canvas-card-head">
              <span className="chip">{item.kind === "chart" ? "Chart" : "KPI"}</span>
              <button
                className="icon-button"
                onClick={() => onUnpin(item)}
                title="Remove from canvas"
                aria-label="Remove from canvas"
              >
                ×
              </button>
            </div>
            <h4 title={item.title}>{item.title}</h4>
            {item.subtitle && (
              <p className="canvas-card-subtitle">{item.subtitle}</p>
            )}
            <div className="canvas-headline">{item.headline}</div>
            {item.kind === "chart" && item.series.length > 0 && (
              <Chart series={item.series} />
            )}
            {item.answer && <p className="canvas-card-answer">{item.answer}</p>}
            <div className="canvas-card-foot muted small">
              {formatTimestamp(item.created_at)}
              {item.source_run_id !== null && ` · run #${item.source_run_id}`}
            </div>
          </article>
        ))}
    </aside>
  );
}
