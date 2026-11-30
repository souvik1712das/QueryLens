"""Golden-question evaluation harness for QueryLens.

Runs the full plan-only pipeline (intent -> generation -> deterministic
validation -> evaluator) against Ollama and scores every answer against the
golden spec. Elasticsearch execution is optional (``--execute``).

The harness is deliberately deterministic: the same reference timestamp is used
for every run, so latency and pass rates are comparable across models, prompts,
and dialects. It never touches the UI and never auto-approves anything outside
this explicit CLI invocation.

Usage::

    python -m tests.eval.run_eval --model qwen2.5-coder:7b
    python -m tests.eval.run_eval --model qwen2.5-coder:7b --dialect esql
    python -m tests.eval.run_eval --model qwen2.5-coder:7b --execute

Reports are written to ``tests/eval/report.md`` and ``tests/eval/report.json``;
a timestamped copy is kept under ``tests/eval/history/``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from querylens.config import Dialect, ESConfig, ProviderConfig
from querylens.es.client import ESClient
from querylens.es.schema import SemanticModel
from querylens.llm.base import LLMError
from querylens.llm.factory import build_provider
from querylens.logging_config import configure_logging
from querylens.presets import XP2P_PRESET
from querylens.query.intent import IntentError
from querylens.query.pipeline import PlanResult, QueryPipeline

EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_QUESTIONS = EVAL_DIR / "golden_questions.yaml"
DEFAULT_REFERENCE = datetime(2026, 11, 10, 8, 15, tzinfo=timezone.utc)

_SUMMARY_METRICS = [
    ("JSON valid", "json_valid"),
    ("Intent schema valid", "intent_valid"),
    ("Deterministic validation", "validation_ok"),
    ("Evaluator pass", "evaluator_pass"),
    ("Evaluator pass on first attempt", "evaluator_first_pass"),
    ("Evaluator warning-free", "evaluator_clean"),
    ("Intent match", "intent_match"),
    ("Required fields present", "fields_ok"),
    ("Required values present", "values_ok"),
    ("No forbidden tokens", "forbidden_ok"),
    ("Ready (all gates)", "ready"),
]


# ── loading ──────────────────────────────────────────────────────────────────


def load_questions(
    path: Path,
    *,
    only: set[str] | None = None,
    tags: set[str] | None = None,
) -> list[dict]:
    if not path.exists():
        raise SystemExit(f"Golden questions not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SystemExit(f"Cannot parse {path}: {exc}") from exc

    if not isinstance(data, list):
        raise SystemExit(f"{path} must contain a YAML list of questions")

    questions: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        question_id = str(item.get("id") or "").strip()
        question = str(item.get("question") or "").strip()
        if not question_id or not question:
            continue
        question_tags = {str(tag) for tag in item.get("tags") or []}
        if only and question_id not in only:
            continue
        if tags and not (tags & question_tags):
            continue
        pinned = str(item.get("dialect") or "").strip().lower()
        if pinned and pinned not in {"auto", "dsl", "esql"}:
            raise SystemExit(
                f"Question '{question_id}' has invalid dialect '{pinned}' "
                "(expected auto, dsl, or esql)"
            )
        questions.append(item)
    return questions


# ── scoring helpers ──────────────────────────────────────────────────────────


def _normalize_field(field: str) -> str:
    field = field.strip().lower()
    return field[:-8] if field.endswith(".keyword") else field


def _same_value(actual: Any, expected: Any) -> bool:
    if isinstance(actual, list) or isinstance(expected, list):
        actual_set = {
            str(value).lower()
            for value in (actual if isinstance(actual, list) else [actual])
        }
        expected_set = {
            str(value).lower()
            for value in (expected if isinstance(expected, list) else [expected])
        }
        return expected_set <= actual_set
    return str(actual).strip().lower() == str(expected).strip().lower()


def _field_in_text(field: str, text: str) -> bool:
    lowered = text.lower()
    for candidate in {field.lower(), _normalize_field(field)}:
        pattern = r"(?<![\w.])" + re.escape(candidate) + r"(?!\w)"
        if re.search(pattern, lowered):
            return True
    return False


def _value_in_text(value: Any, text: str) -> bool:
    needle = str(value)
    pattern = r"(?<![A-Za-z0-9])" + re.escape(needle) + r"(?![A-Za-z0-9])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def _intent_match(plan: PlanResult, expected: dict) -> bool:
    shape = expected.get("shape")
    if shape and plan.intent.expected_shape != shape:
        return False

    metric = expected.get("metric")
    if metric and str(plan.intent.metric.get("type", "")).lower() != str(metric).lower():
        return False

    metric_field = expected.get("metric_field")
    if metric_field:
        actual = str(plan.intent.metric.get("field") or "")
        if _normalize_field(actual) != _normalize_field(str(metric_field)):
            return False

    for wanted in expected.get("filters") or []:
        wanted_field = _normalize_field(str(wanted.get("field") or ""))
        wanted_value = wanted.get("value")
        if not any(
            _normalize_field(str(actual.get("field") or "")) == wanted_field
            and (wanted_value is None or _same_value(actual.get("value"), wanted_value))
            for actual in plan.intent.filters
        ):
            return False

    for wanted_field in expected.get("group_by") or []:
        normalized = _normalize_field(str(wanted_field))
        if not any(
            _normalize_field(str(actual.get("field") or "")) == normalized
            for actual in plan.intent.group_by
        ):
            return False

    return True


def _query_checks(plan: PlanResult, expected: dict) -> tuple[bool, bool, bool]:
    text = plan.query_text or ""
    fields = [str(field) for field in expected.get("must_contain_fields") or []]
    values = list(expected.get("must_contain_values") or [])
    forbidden = [str(token) for token in expected.get("forbidden") or []]

    fields_ok = all(_field_in_text(field, text) for field in fields)
    values_ok = all(_value_in_text(value, text) for value in values)
    forbidden_ok = not any(token.lower() in text.lower() for token in forbidden)
    return fields_ok, values_ok, forbidden_ok


def _iso_z(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _parse_reference(raw: str | None) -> datetime:
    if not raw:
        return DEFAULT_REFERENCE
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


# ── one question ─────────────────────────────────────────────────────────────


def run_question(
    pipeline: QueryPipeline,
    spec: dict,
    *,
    semantic_model: SemanticModel,
    dialect: Dialect,
    reference: datetime,
    execute_client: ESClient | None,
) -> dict:
    question_id = str(spec["id"])
    question = str(spec["question"])
    pinned = str(spec.get("dialect") or "").strip().lower()
    question_dialect = Dialect(pinned) if pinned else dialect
    window_minutes = int(spec.get("window_minutes") or 1440)
    to_dt = reference
    from_dt = to_dt - timedelta(minutes=window_minutes)

    result: dict[str, Any] = {
        "id": question_id,
        "question": question,
        "tags": [str(tag) for tag in spec.get("tags") or []],
        "window_minutes": window_minutes,
        "dialect": question_dialect.value,
        "json_valid": False,
        "intent_valid": False,
        "validation_ok": False,
        "evaluator_pass": False,
        "evaluator_first_pass": False,
        "evaluator_clean": False,
        "timeframe_warning": False,
        "cost_warning": False,
        "resolvability_block": False,
        "intent_match": False,
        "fields_ok": False,
        "values_ok": False,
        "forbidden_ok": False,
        "ready": False,
        "attempts": 0,
        "elapsed_s": None,
        "trace_id": "",
        "error": None,
        "execution_attempted": False,
        "executed_ok": None,
        "execution_error": None,
    }

    started = time.perf_counter()
    try:
        plan = pipeline.plan(
            question,
            index=semantic_model.index,
            time_field=semantic_model.time_field,
            from_ts=_iso_z(from_dt),
            to_ts=_iso_z(to_dt),
            domain=semantic_model.domain,
            mapping=semantic_model.mapping_summary,
            semantic_model=semantic_model,
            dialect_preference=question_dialect,
        )
    except (LLMError, IntentError) as exc:
        result["elapsed_s"] = round(time.perf_counter() - started, 2)
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    except Exception as exc:  # infra errors are recorded, not hidden
        result["elapsed_s"] = round(time.perf_counter() - started, 2)
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    expected = spec.get("expected") or {}
    fields_ok, values_ok, forbidden_ok = _query_checks(plan, expected)

    result.update(
        {
            "json_valid": True,
            "intent_valid": True,
            "validation_ok": plan.validation.ok,
            "evaluator_pass": plan.evaluator.passed,
            "evaluator_first_pass": plan.evaluator.passed and plan.attempts == 1,
            "evaluator_clean": not plan.evaluator.issues,
            "timeframe_warning": any(
                issue.category == "timeframe_too_wide"
                for issue in plan.evaluator.warnings
            ),
            "cost_warning": any(
                issue.category in {"excessive_granularity", "heavy_query"}
                for issue in plan.evaluator.warnings
            ),
            "resolvability_block": any(
                issue.category == "unresolvable_question"
                for issue in plan.evaluator.blockers
            ),
            "intent_match": _intent_match(plan, expected),
            "fields_ok": fields_ok,
            "values_ok": values_ok,
            "forbidden_ok": forbidden_ok,
            "ready": plan.ready,
            "attempts": plan.attempts,
            "elapsed_s": round(plan.elapsed_s, 2),
            "trace_id": plan.trace_id,
            "dialect": plan.dialect.value,
            "dialect_reason": plan.dialect_reason,
            "risk": plan.risk.level.value if hasattr(plan.risk.level, "value") else str(plan.risk.level),
            "validation_summary": plan.validation.summary(),
            "evaluator_verdict": plan.evaluator.verdict,
            "evaluator_issues": [issue.to_dict() for issue in plan.evaluator.issues],
            "query_text": plan.query_text,
            "notes": plan.notes,
        }
    )

    if execute_client is not None and plan.ready:
        result["execution_attempted"] = True
        try:
            if plan.dialect is Dialect.ESQL:
                execute_client.esql(plan.query_text)
            else:
                body = plan.query
                if isinstance(body, str):
                    body = json.loads(body)
                execute_client.search(semantic_model.index, body)
            result["executed_ok"] = True
        except Exception as exc:
            result["executed_ok"] = False
            result["execution_error"] = f"{type(exc).__name__}: {exc}"

    return result


# ── summary + report ─────────────────────────────────────────────────────────


def _count(results: list[dict], key: str, *, denominator: int | None = None) -> tuple[int, int]:
    total = denominator if denominator is not None else len(results)
    passed = sum(1 for item in results if item.get(key) is True)
    return passed, total


def _percent(passed: int, total: int) -> str:
    if total <= 0:
        return "n/a"
    return f"{passed / total * 100:.1f}%"


def summarize(results: list[dict]) -> dict:
    summary: dict[str, Any] = {"questions": len(results)}
    for label, key in _SUMMARY_METRICS:
        passed, total = _count(results, key)
        summary[key] = {
            "label": label,
            "passed": passed,
            "total": total,
            "percent": round(passed / total * 100, 1) if total else 0.0,
        }

    summary["evaluator_signals"] = {
        "timeframe_warnings": sum(
            1 for item in results if item.get("timeframe_warning")
        ),
        "cost_warnings": sum(1 for item in results if item.get("cost_warning")),
        "resolvability_blocks": sum(
            1 for item in results if item.get("resolvability_block")
        ),
        "queries_with_warnings": sum(
            1
            for item in results
            if isinstance(item.get("evaluator_issues"), list)
            and any(
                issue.get("severity") == "warning"
                for issue in item["evaluator_issues"]
            )
        ),
    }

    attempted = [item for item in results if item.get("execution_attempted")]
    if attempted:
        passed = sum(1 for item in attempted if item.get("executed_ok") is True)
        summary["executed_ok"] = {
            "label": "Execution success",
            "passed": passed,
            "total": len(attempted),
            "percent": round(passed / len(attempted) * 100, 1),
        }

    latencies = sorted(
        float(item["elapsed_s"])
        for item in results
        if isinstance(item.get("elapsed_s"), (int, float))
    )
    if latencies:
        p95_index = min(len(latencies) - 1, round(0.95 * (len(latencies) - 1)))
        summary["latency_s"] = {
            "p50": round(statistics.median(latencies), 2),
            "p95": round(latencies[p95_index], 2),
            "max": round(max(latencies), 2),
        }
    return summary


def _flag(value: Any) -> str:
    return "Y" if value is True else "N"


def render_markdown(
    results: list[dict],
    summary: dict,
    *,
    provider: str,
    model: str,
    dialect: str,
    reference: datetime,
    mode: str,
    generated: datetime,
) -> str:
    lines: list[str] = [
        "# QueryLens evaluation report",
        "",
        f"- **Generated:** {_iso_z(generated)}",
        f"- **Provider:** {provider} · `{model}`",
        f"- **Dialect requested:** {dialect}",
        "- **Note:** a question may pin its own dialect; the per-question table shows the",
        "  dialect actually used.",
        f"- **Mode:** {mode}",
        f"- **Reference time:** {_iso_z(reference)}",
        f"- **Questions:** {summary['questions']}",
        "",
        "## Summary",
        "",
        "| Metric | Result |",
        "|---|---|",
    ]

    for _label, key in _SUMMARY_METRICS:
        entry = summary[key]
        lines.append(
            f"| {entry['label']} | {entry['passed']}/{entry['total']} "
            f"({_percent(entry['passed'], entry['total'])}) |"
        )
    if "executed_ok" in summary:
        entry = summary["executed_ok"]
        lines.append(
            f"| {entry['label']} | {entry['passed']}/{entry['total']} "
            f"({_percent(entry['passed'], entry['total'])}) |"
        )
    latency = summary.get("latency_s")
    if latency:
        lines.append(
            f"| Latency p50 / p95 / max | {latency['p50']}s / {latency['p95']}s / "
            f"{latency['max']}s |"
        )

    signals = summary.get("evaluator_signals") or {}
    if signals:
        lines.extend(
            [
                "",
                "## Evaluator signals",
                "",
                "| Signal | Questions |",
                "|---|---|",
                f"| Wide timeframe warnings (> 15 days) | {signals.get('timeframe_warnings', 0)} |",
                f"| Cost/granularity warnings | {signals.get('cost_warnings', 0)} |",
                f"| Resolvability blockers | {signals.get('resolvability_blocks', 0)} |",
                f"| Queries with any warning | {signals.get('queries_with_warnings', 0)} |",
            ]
        )

    lines.extend(
        [
            "",
            "## Per question",
            "",
            "| # | id | dialect | ready | valid | evaluator | 1st | warn | intent | fields | values | attempts | elapsed |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
    )
    for index, item in enumerate(results, 1):
        elapsed = item.get("elapsed_s")
        elapsed_text = f"{elapsed}s" if isinstance(elapsed, (int, float)) else "-"
        lines.append(
            f"| {index} | `{item['id']}` | {item.get('dialect', '-')} | "
            f"{_flag(item.get('ready'))} | {_flag(item.get('validation_ok'))} | "
            f"{_flag(item.get('evaluator_pass'))} | {_flag(item.get('evaluator_first_pass'))} | "
            f"{len(item.get('evaluator_issues') or [])} | "
            f"{_flag(item.get('intent_match'))} | {_flag(item.get('fields_ok'))} | "
            f"{_flag(item.get('values_ok'))} | {item.get('attempts', 0)} | {elapsed_text} |"
        )

    failures = [item for item in results if not item.get("ready")]
    lines.extend(["", "## Failures", ""])
    if not failures:
        lines.append("None. Every question passed all gates.")
    else:
        for item in failures:
            lines.extend(
                [
                    f"### `{item['id']}` — {item['question']}",
                    "",
                    f"- Trace: `{item.get('trace_id') or '-'}`",
                    f"- Attempts: {item.get('attempts', 0)}",
                    f"- Validation: {item.get('validation_summary') or '-'}",
                    f"- Evaluator: {item.get('evaluator_verdict') or '-'}",
                ]
            )
            if item.get("error"):
                lines.append(f"- Error: `{item['error']}`")
            if item.get("execution_error"):
                lines.append(f"- Execution error: `{item['execution_error']}`")
            if item.get("evaluator_issues"):
                lines.append("- Evaluator issues:")
                for issue in item["evaluator_issues"]:
                    lines.append(
                        f"  - `{issue.get('category')}/{issue.get('severity')}`: "
                        f"{issue.get('fix')}"
                    )
            query_text = item.get("query_text") or ""
            if query_text:
                fence = "esql" if item.get("dialect") == "esql" else "json"
                lines.extend(["", f"```{fence}", query_text, "```"])
            lines.append("")

    lines.append("")
    return "\n".join(lines)


def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-") or "model"


def write_reports(
    results: list[dict],
    summary: dict,
    *,
    out_dir: Path,
    provider: str,
    model: str,
    dialect: str,
    reference: datetime,
    mode: str,
) -> tuple[Path, Path, Path]:
    generated = datetime.now(timezone.utc)
    markdown = render_markdown(
        results,
        summary,
        provider=provider,
        model=model,
        dialect=dialect,
        reference=reference,
        mode=mode,
        generated=generated,
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    report_md = out_dir / "report.md"
    report_json = out_dir / "report.json"
    report_md.write_text(markdown, encoding="utf-8")

    payload = {
        "generated": _iso_z(generated),
        "provider": provider,
        "model": model,
        "dialect": dialect,
        "mode": mode,
        "reference": _iso_z(reference),
        "summary": summary,
        "results": results,
    }
    report_json.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    history_dir = out_dir / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    stamp = generated.strftime("%Y%m%dT%H%M%SZ")
    history = history_dir / f"{stamp}-{provider}-{_slug(model)}-{dialect}.json"
    history.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return report_md, report_json, history


# ── CLI ──────────────────────────────────────────────────────────────────────


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run QueryLens golden questions against a local LLM provider."
    )
    parser.add_argument(
        "--provider",
        choices=["ollama"],
        default="ollama",
        help="Inference runtime (Ollama only)",
    )
    parser.add_argument(
        "--model",
        default=os.getenv("QUERYLENS_MODEL", "qwen2.5-coder:7b"),
        help="Ollama model name",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Ollama URL; defaults to http://localhost:11434",
    )
    parser.add_argument(
        "--dialect",
        choices=["auto", "dsl", "esql"],
        default="dsl",
        help="Dialect to evaluate (default: dsl, which needs no cluster)",
    )
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--only", default="", help="Comma-separated question ids")
    parser.add_argument(
        "--tag", action="append", default=[], help="Only questions with this tag"
    )
    parser.add_argument("--limit", type=int, default=0, help="Max questions to run")
    parser.add_argument(
        "--reference",
        default=None,
        help="ISO timestamp used as 'now' for every question (default: fixed eval time)",
    )
    parser.add_argument("--timeout", type=int, default=900, help="Per-LLM-call timeout")
    parser.add_argument("--max-evaluator-loops", type=int, default=2)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Execute ready plans against Elasticsearch (requires QUERYLENS_ES_*)",
    )
    parser.add_argument(
        "--out-dir", type=Path, default=EVAL_DIR, help="Report directory"
    )
    parser.add_argument(
        "--log-level", default=os.getenv("QUERYLENS_LOG_LEVEL", "INFO")
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    reference = _parse_reference(args.reference)

    only = {item.strip() for item in args.only.split(",") if item.strip()}
    tags = {tag.strip() for tag in args.tag if tag.strip()}
    questions = load_questions(args.questions, only=only or None, tags=tags or None)
    if args.limit > 0:
        questions = questions[: args.limit]
    if not questions:
        print("No questions matched the filters.", file=sys.stderr)
        return 2

    configure_logging(log_dir=args.out_dir / "logs", level=args.log_level)

    provider = build_provider(
        ProviderConfig(
            base_url=args.base_url or "http://localhost:11434",
            model=args.model,
            timeout=args.timeout,
        )
    )
    health = provider.health()
    if not health.ok:
        print(f"Provider unavailable: {health.detail}", file=sys.stderr)
        return 2
    if health.models and args.model not in health.models:
        print(
            f"Warning: model '{args.model}' is not in the provider's model list.",
            file=sys.stderr,
        )

    execute_client: ESClient | None = None
    needs_esql = args.dialect != "dsl" or any(
        str(item.get("dialect") or "").strip().lower() == "esql"
        for item in questions
    )
    esql_available = needs_esql
    if args.execute:
        es_config = ESConfig.from_env()
        if not es_config.is_configured:
            print(
                "Execution requested but QUERYLENS_ES_HOST is not set.",
                file=sys.stderr,
            )
            return 2
        execute_client = ESClient.from_config(es_config)
        capabilities = execute_client.capabilities()
        esql_available = capabilities.esql_available
        if args.dialect == "esql" and not esql_available:
            print(
                f"ES|QL requested but the cluster ({capabilities.version}) does not support it.",
                file=sys.stderr,
            )
            return 2
        if needs_esql and not esql_available:
            print(
                "Warning: ES|QL is unavailable; ES|QL-pinned questions will fall back to DSL.",
                file=sys.stderr,
            )

    semantic_model = SemanticModel.from_context(
        XP2P_PRESET.index,
        XP2P_PRESET.time_field,
        XP2P_PRESET.domain,
        XP2P_PRESET.mapping,
    )
    pipeline = QueryPipeline(
        provider,
        execute_client,
        max_evaluator_loops=args.max_evaluator_loops,
        esql_available=esql_available,
    )
    dialect_preference = Dialect(args.dialect)

    print(
        f"QueryLens eval | provider={args.provider} model={args.model} "
        f"dialect={args.dialect} questions={len(questions)}"
    )
    print(f"Reference time: {_iso_z(reference)}")
    print(f"Mode: {'plan + execute' if args.execute else 'plan-only'}\n")

    results: list[dict] = []
    for index, spec in enumerate(questions, 1):
        print(f"[{index:>2}/{len(questions)}] {spec['id']} ... ", end="", flush=True)
        result = run_question(
            pipeline,
            spec,
            semantic_model=semantic_model,
            dialect=dialect_preference,
            reference=reference,
            execute_client=execute_client,
        )
        results.append(result)
        if result.get("error"):
            print(f"ERROR · {result['error'][:160]}")
        else:
            print(
                f"ready={_flag(result['ready'])} valid={_flag(result['validation_ok'])} "
                f"evaluator={_flag(result['evaluator_pass'])} "
                f"intent={_flag(result['intent_match'])} "
                f"attempts={result['attempts']} {result['elapsed_s']}s"
            )

    summary = summarize(results)
    mode = "plan + execute" if args.execute else "plan-only"
    report_md, report_json, history = write_reports(
        results,
        summary,
        out_dir=args.out_dir,
        provider=args.provider,
        model=args.model,
        dialect=args.dialect,
        reference=reference,
        mode=mode,
    )

    print("\nSummary")
    for _label, key in _SUMMARY_METRICS:
        entry = summary[key]
        print(
            f"  {entry['label']:<30} {entry['passed']:>3}/{entry['total']:<3} "
            f"({_percent(entry['passed'], entry['total'])})"
        )
    if "executed_ok" in summary:
        entry = summary["executed_ok"]
        print(
            f"  {entry['label']:<30} {entry['passed']:>3}/{entry['total']:<3} "
            f"({_percent(entry['passed'], entry['total'])})"
        )
    latency = summary.get("latency_s")
    if latency:
        print(f"  Latency p50/p95/max            {latency['p50']}s / {latency['p95']}s / {latency['max']}s")

    print(f"\nReport:  {report_md}")
    print(f"JSON:    {report_json}")
    print(f"History: {history}")
    return 0 if all(item.get("ready") for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
