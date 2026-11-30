"""Durable conversations and messages for multi-turn QueryLens sessions.

Only small summaries are stored (questions, plans, answers, metadata). Raw
Elasticsearch documents are deliberately never persisted.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from querylens.config import default_db_path
from querylens.logging_config import get_logger, log_event

logger = get_logger("store.conversations")

MAX_MESSAGES_PER_CONVERSATION = 200
MAX_CONVERSATIONS = 100

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_messages_conversation
    ON messages (conversation_id, id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value or {}, default=str)


@dataclass
class Conversation:
    id: str
    title: str
    created_at: str
    updated_at: str
    message_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "message_count": self.message_count,
        }


@dataclass
class Message:
    id: int
    conversation_id: str
    role: str
    content: str
    created_at: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "conversation_id": self.conversation_id,
            "role": self.role,
            "content": self.content,
            "created_at": self.created_at,
            "metadata": self.metadata,
        }


class ConversationStore:
    """SQLite-backed conversation store sharing the audit database file."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        max_messages: int = MAX_MESSAGES_PER_CONVERSATION,
        max_conversations: int = MAX_CONVERSATIONS,
    ) -> None:
        self.path = Path(path) if path else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_messages = max(2, int(max_messages))
        self.max_conversations = max(1, int(max_conversations))
        with self._connect() as connection:
            connection.executescript(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _conversation(row: sqlite3.Row) -> Conversation:
        return Conversation(
            id=str(row["id"]),
            title=str(row["title"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            message_count=int(row["message_count"] or 0)
            if "message_count" in row.keys()
            else 0,
        )

    @staticmethod
    def _message(row: sqlite3.Row) -> Message:
        try:
            metadata = json.loads(str(row["metadata_json"] or "{}"))
        except (TypeError, ValueError):
            metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}
        return Message(
            id=int(row["id"]),
            conversation_id=str(row["conversation_id"]),
            role=str(row["role"]),
            content=str(row["content"]),
            created_at=str(row["created_at"]),
            metadata=metadata,
        )

    # ── conversations ────────────────────────────────────────────────────────

    def create(self, title: str = "New conversation") -> Conversation:
        now = _now()
        conversation_id = f"conv_{secrets.token_hex(8)}"
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (conversation_id, (title or "New conversation").strip()[:200], now, now),
            )
            self._prune_conversations(connection)
            row = connection.execute(
                "SELECT id, title, created_at, updated_at, 0 AS message_count "
                "FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
        log_event("conversation_created", logger=logger, conversation_id=conversation_id)
        assert row is not None
        return self._conversation(row)

    def get(self, conversation_id: str) -> Conversation | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT c.id, c.title, c.created_at, c.updated_at,
                       COUNT(m.id) AS message_count
                FROM conversations c
                LEFT JOIN messages m ON m.conversation_id = c.id
                WHERE c.id = ?
                GROUP BY c.id
                """,
                (conversation_id,),
            ).fetchone()
        return self._conversation(row) if row else None

    def list(self, limit: int = 50) -> list[Conversation]:
        limit = max(1, min(int(limit), 200))
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT c.id, c.title, c.created_at, c.updated_at,
                       COUNT(m.id) AS message_count
                FROM conversations c
                LEFT JOIN messages m ON m.conversation_id = c.id
                GROUP BY c.id
                ORDER BY c.updated_at DESC, c.rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._conversation(row) for row in rows]

    def rename(self, conversation_id: str, title: str) -> Conversation | None:
        cleaned = (title or "").strip()[:200]
        if not cleaned:
            return None
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (cleaned, _now(), conversation_id),
            )
        if not cursor.rowcount:
            return None
        return self.get(conversation_id)

    def delete(self, conversation_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM conversations WHERE id = ?", (conversation_id,)
            )
        deleted = bool(cursor.rowcount)
        if deleted:
            log_event(
                "conversation_deleted", logger=logger, conversation_id=conversation_id
            )
        return deleted

    def touch(self, conversation_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (_now(), conversation_id),
            )

    def _prune_conversations(self, connection: sqlite3.Connection) -> None:
        rows = connection.execute(
            "SELECT id FROM conversations ORDER BY updated_at DESC, rowid DESC"
        ).fetchall()
        for row in rows[self.max_conversations :]:
            connection.execute("DELETE FROM conversations WHERE id = ?", (row["id"],))

    # ── messages ─────────────────────────────────────────────────────────────

    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        metadata: dict[str, Any] | None = None,
    ) -> Message | None:
        if role not in {"user", "assistant", "system"}:
            raise ValueError(f"Unsupported message role: {role}")
        if not (content or "").strip():
            return None
        now = _now()
        with self._connect() as connection:
            if connection.execute(
                "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone() is None:
                return None
            cursor = connection.execute(
                "INSERT INTO messages (conversation_id, role, content, metadata_json, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                (conversation_id, role, content.strip()[:8000], _json(metadata), now),
            )
            message_id = int(cursor.lastrowid)
            connection.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )
            self._prune_messages(connection, conversation_id)
            row = connection.execute(
                "SELECT * FROM messages WHERE id = ?", (message_id,)
            ).fetchone()
        assert row is not None
        return self._message(row)

    def _prune_messages(
        self, connection: sqlite3.Connection, conversation_id: str
    ) -> None:
        rows = connection.execute(
            "SELECT id FROM messages WHERE conversation_id = ? ORDER BY id DESC",
            (conversation_id,),
        ).fetchall()
        for row in rows[self.max_messages :]:
            connection.execute("DELETE FROM messages WHERE id = ?", (row["id"],))

    def delete_from(self, conversation_id: str, message_id: int) -> bool:
        """Delete a message and everything after it (used when regenerating)."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id FROM messages WHERE id = ? AND conversation_id = ?",
                (message_id, conversation_id),
            ).fetchone()
            if row is None:
                return False
            connection.execute(
                "DELETE FROM messages WHERE conversation_id = ? AND id >= ?",
                (conversation_id, message_id),
            )
        log_event(
            "conversation_truncated",
            logger=logger,
            conversation_id=conversation_id,
            message_id=message_id,
        )
        return True

    def messages(self, conversation_id: str, limit: int = 100) -> list[Message]:
        limit = max(1, min(int(limit), 500))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM messages WHERE conversation_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (conversation_id, limit),
            ).fetchall()
        return [self._message(row) for row in reversed(rows)]

    def turns(self, conversation_id: str, limit: int = 6) -> list[dict[str, Any]]:
        """Chronological role/content turns for the rewrite stage."""
        return [
            {"role": message.role, "content": message.content, "metadata": message.metadata}
            for message in self.messages(conversation_id, limit=limit)
        ]
