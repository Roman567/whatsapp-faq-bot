"""Хранилище бота: SQLite (дедупликация, история диалогов, режим оператора)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_messages (
    message_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversations (
    phone TEXT PRIMARY KEY,
    name TEXT,
    handoff INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    phone TEXT NOT NULL,
    role TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_phone_id ON messages(phone, id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    # ---------- Дедупликация вебхуков ----------
    def claim_message(self, message_id: str) -> bool:
        """True — сообщение новое; False — уже обрабатывали (повтор от Meta)."""
        message_id = (message_id or "").strip()
        if not message_id:
            return True
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO processed_messages (message_id, created_at) VALUES (?, ?)",
                (message_id, _now()),
            )
            return cur.rowcount == 1

    # ---------- Диалоги ----------
    def _touch_conversation(self, conn: sqlite3.Connection, phone: str, name: str | None) -> None:
        now = _now()
        conn.execute(
            """
            INSERT INTO conversations (phone, name, handoff, updated_at)
            VALUES (?, ?, 0, ?)
            ON CONFLICT(phone) DO UPDATE SET
                name = COALESCE(NULLIF(excluded.name, ''), conversations.name),
                updated_at = excluded.updated_at
            """,
            (phone, name or "", now),
        )

    def add_message(self, phone: str, role: str, body: str, name: str | None = None) -> None:
        with self._connect() as conn:
            self._touch_conversation(conn, phone, name)
            conn.execute(
                "INSERT INTO messages (phone, role, body, created_at) VALUES (?, ?, ?, ?)",
                (phone, role, body, _now()),
            )

    def history(self, phone: str, limit: int = 12) -> list[dict[str, str]]:
        """Последние сообщения в хронологическом порядке: [{role, content}]."""
        if limit <= 0:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT role, body FROM messages WHERE phone = ? ORDER BY id DESC LIMIT ?",
                (phone, limit),
            ).fetchall()
        return [{"role": row["role"], "content": row["body"]} for row in reversed(rows)]

    def has_history(self, phone: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM messages WHERE phone = ? LIMIT 1", (phone,)
            ).fetchone()
        return row is not None

    def clear_history(self, phone: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM messages WHERE phone = ?", (phone,))
            conn.execute(
                "UPDATE conversations SET handoff = 0, updated_at = ? WHERE phone = ?",
                (_now(), phone),
            )

    # ---------- Режим оператора ----------
    def is_handoff(self, phone: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT handoff FROM conversations WHERE phone = ?", (phone,)
            ).fetchone()
        return bool(row and row["handoff"])

    def set_handoff(self, phone: str, enabled: bool) -> None:
        with self._connect() as conn:
            self._touch_conversation(conn, phone, None)
            conn.execute(
                "UPDATE conversations SET handoff = ?, updated_at = ? WHERE phone = ?",
                (1 if enabled else 0, _now(), phone),
            )

    # ---------- Служебное ----------
    def stats(self) -> dict[str, int]:
        with self._connect() as conn:
            messages = conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"]
            conversations = conn.execute("SELECT COUNT(*) AS c FROM conversations").fetchone()["c"]
            handoffs = conn.execute(
                "SELECT COUNT(*) AS c FROM conversations WHERE handoff = 1"
            ).fetchone()["c"]
            processed = conn.execute("SELECT COUNT(*) AS c FROM processed_messages").fetchone()["c"]
        return {
            "messages": int(messages),
            "conversations": int(conversations),
            "handoffs": int(handoffs),
            "processed": int(processed),
        }

    def reset_all(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM messages")
            conn.execute("DELETE FROM conversations")
            conn.execute("DELETE FROM processed_messages")
