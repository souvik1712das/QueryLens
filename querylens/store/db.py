"""SQLite audit store — self-hosted, no external service."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from querylens.config import default_db_path
from querylens.logging_config import get_logger, log_event, log_exception

logger = get_logger("store.db")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS query_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    trace_id TEXT,
    question TEXT NOT NULL,
    intent_json TEXT,
    query_text TEXT,
    dialect TEXT,
    evaluator_json TEXT,
    risk_json TEXT,
    policy TEXT,
    approved INTEGER,
    executed INTEGER,
    result_meta_json TEXT,
    timings_json TEXT,
    error TEXT,
    conversation_id TEXT,
    original_question TEXT
);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER,
    rating INTEGER,
    comment TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES query_runs (id)
);
"""


def _json(value: Any) -> str:
    return json.dumps(value, default=str)


class AuditStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(_SCHEMA)
            # Forward migration for databases created before trace ids existed.
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(query_runs)")
            }
            if "trace_id" not in columns:
                connection.execute("ALTER TABLE query_runs ADD COLUMN trace_id TEXT")
                log_event("audit_schema_migrated", logger=logger, column="trace_id")
            if "evaluator_json" not in columns:
                connection.execute(
                    "ALTER TABLE query_runs ADD COLUMN evaluator_json TEXT"
                )
                if "critic_json" in columns:
                    connection.execute(
                        "UPDATE query_runs SET evaluator_json = critic_json "
                        "WHERE evaluator_json IS NULL"
                    )
                log_event(
                    "audit_schema_migrated", logger=logger, column="evaluator_json"
                )
            for column in ("conversation_id", "original_question"):
                if column not in columns:
                    connection.execute(
                        f"ALTER TABLE query_runs ADD COLUMN {column} TEXT"
                    )
                    log_event(
                        "audit_schema_migrated", logger=logger, column=column
                    )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def log_run(
        self,
        *,
        question: str,
        intent: dict,
        query_text: str,
        dialect: str,
        evaluator: dict,
        risk: dict,
        policy: str,
        approved: bool,
        executed: bool,
        result_meta: dict | None = None,
        timings: dict | None = None,
        error: str | None = None,
        trace_id: str | None = None,
        conversation_id: str | None = None,
        original_question: str | None = None,
    ) -> int:
        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO query_runs (
                        created_at, trace_id, question, intent_json, query_text,
                        dialect, evaluator_json, risk_json, policy, approved, executed,
                        result_meta_json, timings_json, error, conversation_id,
                        original_question
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        datetime.now(timezone.utc).isoformat(),
                        trace_id,
                        question,
                        _json(intent),
                        query_text,
                        dialect,
                        _json(evaluator),
                        _json(risk),
                        policy,
                        int(approved),
                        int(executed),
                        _json(result_meta or {}),
                        _json(timings or {}),
                        error,
                        conversation_id,
                        original_question,
                    ),
                )
                run_id = int(cursor.lastrowid)
        except Exception as exc:
            log_exception(
                "audit_write_failed",
                exc,
                logger=logger,
                trace_id=trace_id,
                executed=executed,
            )
            raise
        log_event(
            "audit_run_written",
            logger=logger,
            run_id=run_id,
            trace_id=trace_id,
            dialect=dialect,
            approved=approved,
            executed=executed,
            has_error=bool(error),
        )
        return run_id

    def log_feedback(self, run_id: int | None, rating: int, comment: str = "") -> None:
        if run_id is None:
            return
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO feedback (run_id, rating, comment, created_at) VALUES (?, ?, ?, ?)",
                (run_id, rating, comment, datetime.now(timezone.utc).isoformat()),
            )
        log_event(
            "audit_feedback_written",
            logger=logger,
            run_id=run_id,
            rating=rating,
        )

    def recent_runs(self, limit: int = 20) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM query_runs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]
