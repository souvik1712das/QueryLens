"""Rotating, traceable, redacted logging for QueryLens.

Every user request gets a trace id that is attached to every log record. The
file handler rotates on size so a long-running self-hosted deployment cannot
fill the disk. Credentials and tokens are redacted before anything is written.

Environment variables
---------------------
QUERYLENS_LOG_DIR        directory for querylens.log (default ~/.querylens/logs)
QUERYLENS_LOG_LEVEL      DEBUG / INFO / WARNING / ERROR (default INFO)
QUERYLENS_LOG_MAX_BYTES  max size of one log file (default 5 MB)
QUERYLENS_LOG_BACKUPS    number of rotated files to keep (default 5)
QUERYLENS_LOG_CONSOLE    "true" to also log to stderr (default false)
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import uuid
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterator

_TRACE_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "querylens_trace_id", default="-"
)
_CONFIGURED = False
_LOG_PATH: Path | None = None
_FILE_HANDLER: RotatingFileHandler | None = None

_SENSITIVE_TOKENS = {
    "pass",
    "password",
    "passwd",
    "passphrase",
    "secret",
    "token",
    "authorization",
    "auth",
    "cookie",
    "session",
    "credential",
    "credentials",
    "apikey",
    "privatekey",
    "accesskey",
    "secretkey",
    "clientsecret",
}
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_KEY_SPLIT = re.compile(r"[^a-z0-9]+")


def is_sensitive_key(key: str) -> bool:
    """True for credential-like keys, without matching words like 'passed'.

    Keys are split on separators and camelCase, so ``db_password`` and
    ``apiKey`` match while ``evaluator_passed``, ``bypass``, and ``author`` do not.
    """
    if not key:
        return False
    spaced = _CAMEL_BOUNDARY.sub("_", key)
    tokens = [token for token in _KEY_SPLIT.split(spaced.lower()) if token]
    if any(token in _SENSITIVE_TOKENS for token in tokens):
        return True
    return "".join(tokens) in _SENSITIVE_TOKENS


def _resolve_log_target(log_dir: str | Path | None) -> Path:
    if log_dir is None:
        return log_path()
    target = Path(log_dir).expanduser()
    if target.suffix.lower() in {".log", ".txt"}:
        return target
    return target / "querylens.log"
_URL_CREDENTIALS = re.compile(r"(https?://[^:/\s]+:)([^@\s]+)(@)", re.IGNORECASE)
_HEADER_SECRET = re.compile(
    r"(?i)\b(authorization|api[_-]?key|password|token)\b"
    r"(\s*[:=]\s*)(?:bearer\s+)?([^\s,;\"']+)"
)

_FORMAT = "%(asctime)s %(levelname)-7s [%(trace_id)s] %(name)s: %(message)s"


def default_log_dir() -> Path:
    raw = os.getenv("QUERYLENS_LOG_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".querylens" / "logs"


def log_path() -> Path:
    return _LOG_PATH or (default_log_dir() / "querylens.log")


def current_trace_id() -> str:
    return _TRACE_ID.get()


def new_trace_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"ql-{stamp}-{uuid.uuid4().hex[:8]}"


def bind_trace_id(trace_id: str | None = None) -> str:
    """Bind a trace id without a scope; returns the active id."""
    value = trace_id or new_trace_id()
    _TRACE_ID.set(value)
    return value


@contextmanager
def trace_context(trace_id: str | None = None) -> Iterator[str]:
    """Bind a trace id to the current context for the duration of a request."""
    value = trace_id or new_trace_id()
    token = _TRACE_ID.set(value)
    try:
        yield value
    finally:
        _TRACE_ID.reset(token)


def redact_text(text: str) -> str:
    if not text:
        return text
    text = _URL_CREDENTIALS.sub(r"\1***\3", text)
    return _HEADER_SECRET.sub(lambda match: f"{match.group(1)}{match.group(2)}***", text)


def redact(value: Any, key: str = "") -> Any:
    """Recursively redact secrets from a value before logging it."""
    if key and is_sensitive_key(key):
        return "***"
    if isinstance(value, dict):
        return {str(k): redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


class TraceIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "trace_id", None):
            record.trace_id = current_trace_id()
        return True


def configure_logging(
    *,
    log_dir: str | Path | None = None,
    level: str | int | None = None,
    max_bytes: int | None = None,
    backup_count: int | None = None,
    console: bool | None = None,
) -> Path:
    """Configure the ``querylens`` logger once and return the log file path."""
    global _CONFIGURED, _LOG_PATH, _FILE_HANDLER
    if _CONFIGURED and _FILE_HANDLER is not None:
        return log_path()

    target = _resolve_log_target(log_dir)
    target.parent.mkdir(parents=True, exist_ok=True)

    level_name = str(level or os.getenv("QUERYLENS_LOG_LEVEL", "INFO")).upper()
    level_value = getattr(logging, level_name, logging.INFO)
    max_bytes = max_bytes or int(
        os.getenv("QUERYLENS_LOG_MAX_BYTES", str(5_000_000))
    )
    backup_count = backup_count or int(os.getenv("QUERYLENS_LOG_BACKUPS", "5"))
    if console is None:
        console = os.getenv("QUERYLENS_LOG_CONSOLE", "false").lower() in {
            "1",
            "true",
            "yes",
        }

    logger = logging.getLogger("querylens")
    logger.setLevel(level_value)
    logger.propagate = False
    for handler in list(logger.handlers):
        if getattr(handler, "_querylens_handler", False):
            logger.removeHandler(handler)

    formatter = logging.Formatter(_FORMAT, datefmt="%Y-%m-%dT%H:%M:%S%z")

    file_handler = RotatingFileHandler(
        target,
        maxBytes=max(10_000, max_bytes),
        backupCount=max(1, backup_count),
        encoding="utf-8",
    )
    file_handler.setLevel(level_value)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(TraceIdFilter())
    file_handler._querylens_handler = True  # type: ignore[attr-defined]
    logger.addHandler(file_handler)

    if console:
        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(level_value)
        stream_handler.setFormatter(formatter)
        stream_handler.addFilter(TraceIdFilter())
        stream_handler._querylens_handler = True  # type: ignore[attr-defined]
        logger.addHandler(stream_handler)

    _FILE_HANDLER = file_handler
    _LOG_PATH = target
    _CONFIGURED = True

    logger.info(
        "logging_configured path=%s level=%s max_bytes=%s backups=%s console=%s",
        target,
        level_name,
        max_bytes,
        backup_count,
        console,
    )
    return target


def get_logger(name: str = "") -> logging.Logger:
    return logging.getLogger(f"querylens.{name}" if name else "querylens")


def log_event(
    event: str,
    *,
    level: int = logging.INFO,
    logger: logging.Logger | None = None,
    exc_info: BaseException | bool | None = None,
    **fields: Any,
) -> None:
    """Log an event with redacted structured fields on one line."""
    target = logger or get_logger()
    safe = {key: redact(value, key) for key, value in fields.items()}
    message = event
    if safe:
        message += " " + json.dumps(safe, default=str, ensure_ascii=False)
    target.log(level, message[:12000], exc_info=exc_info)


def log_exception(
    event: str,
    exc: BaseException,
    *,
    logger: logging.Logger | None = None,
    level: int = logging.ERROR,
    **fields: Any,
) -> None:
    log_event(
        event,
        level=level,
        logger=logger,
        exc_info=exc,
        error_type=type(exc).__name__,
        error=str(exc),
        **fields,
    )


def tail_log(lines: int = 200, path: str | Path | None = None) -> str:
    target = Path(path) if path else log_path()
    if not target.exists():
        return ""
    with target.open("r", encoding="utf-8", errors="replace") as handle:
        return "".join(deque(handle, maxlen=max(1, lines)))


def read_log_bytes(path: str | Path | None = None) -> bytes:
    target = Path(path) if path else log_path()
    if not target.exists():
        return b""
    return target.read_bytes()
