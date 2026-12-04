"""SQLite session memory for the independent agent brain."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

_SERVICE_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_DB_PATH = str((_SERVICE_ROOT / "data" / "memory.db").resolve())

_SCHEMA = """
CREATE TABLE IF NOT EXISTS session_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_session_id ON session_messages(session_id, id);
"""


class SQLiteMemoryStore:
    """Persist dialogue turns in SQLite and trim them when they are read.

    ``get_history`` keeps the newest ``max_turns`` turns in chronological order,
    then drops oldest turns until the content is within ``max_chars``. Passing
    ``max_turns=None`` uses the limit from construction. A turn is a user message
    plus the assistant message that follows it, when that reply is still stored.
    """

    def __init__(
        self,
        db_path: str | None = None,
        *,
        max_turns: int = 10,
        max_chars: int = 6000,
    ) -> None:
        if max_turns < 0 or max_chars < 0:
            raise ValueError("max_turns and max_chars must be >= 0")
        self._max_turns = max_turns
        self._max_chars = max_chars
        self._db_path = _DEFAULT_DB_PATH if db_path is None else db_path
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        # One connection keeps ":memory:" alive across worker threads.
        # Those threads differ, so check_same_thread is off and _lock serializes use.
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.executescript(_SCHEMA)
        except Exception:
            self._conn.close()
            self._conn = None
            raise

    async def get_history(self, session_id: str, max_turns: int | None = None) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._get_history_sync, session_id, max_turns)

    async def append_turn(self, session_id: str, user_text: str, assistant_text: str) -> None:
        await asyncio.to_thread(self._append_turn_sync, session_id, user_text, assistant_text)

    async def truncate_last_assistant(self, session_id: str, played_text: str) -> bool:
        return await asyncio.to_thread(self._truncate_last_assistant_sync, session_id, played_text)

    async def clear(self, session_id: str) -> None:
        await asyncio.to_thread(self._clear_sync, session_id)

    def close(self) -> None:
        with self._lock:
            conn = self._conn
            self._conn = None
            if conn is not None:
                conn.close()

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("memory store is closed")
        return self._conn

    def _get_history_sync(self, session_id: str, max_turns: int | None) -> list[dict[str, Any]]:
        limit = self._max_turns if max_turns is None else max_turns
        if limit <= 0:
            return []
        with self._lock:
            rows = self._connection().execute(
                """
                SELECT role, content
                FROM session_messages
                WHERE session_id = ?
                ORDER BY created_at ASC, id ASC
                """,
                (session_id,),
            ).fetchall()
        messages = [{"role": row["role"], "content": row["content"]} for row in rows]
        turns = _group_turns(messages)[-limit:]
        while turns and _content_chars(turns) > self._max_chars:
            del turns[0]
        return [message for turn in turns for message in turn]

    def _append_turn_sync(self, session_id: str, user_text: str, assistant_text: str) -> None:
        created_at = time.time()
        with self._lock:
            conn = self._connection()
            conn.execute("BEGIN")
            try:
                conn.executemany(
                    """
                    INSERT INTO session_messages (session_id, role, content, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        (session_id, "user", user_text, created_at),
                        (session_id, "assistant", assistant_text, created_at),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def _truncate_last_assistant_sync(self, session_id: str, played_text: str) -> bool:
        played = played_text.strip()
        with self._lock:
            conn = self._connection()
            row = conn.execute(
                """
                SELECT id, role
                FROM session_messages
                WHERE session_id = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (session_id,),
            ).fetchone()
            if row is None or row["role"] != "assistant":
                return False
            if played:
                conn.execute(
                    "UPDATE session_messages SET content = ? WHERE id = ?",
                    (played, row["id"]),
                )
            else:
                conn.execute("DELETE FROM session_messages WHERE id = ?", (row["id"],))
            return True

    def _clear_sync(self, session_id: str) -> None:
        with self._lock:
            self._connection().execute(
                "DELETE FROM session_messages WHERE session_id = ?",
                (session_id,),
            )


def _group_turns(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    turns: list[list[dict[str, Any]]] = []
    for message in messages:
        if message["role"] == "user" or not turns or turns[-1][-1]["role"] != "user":
            turns.append([message])
        else:
            turns[-1].append(message)
    return turns


def _content_chars(turns: list[list[dict[str, Any]]]) -> int:
    return sum(len(message["content"]) for turn in turns for message in turn)
