"""JSONL 录制与 SQLite 会话索引。历史会话超过上限时删除最旧的已结束会话。"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class RecordingStore:
    def __init__(self, data_dir: Path, max_sessions: int = 50) -> None:
        self.data_dir = Path(data_dir)
        self.sessions_dir = self.data_dir / "sessions"
        self.db_path = self.data_dir / "index.db"
        self.max_sessions = max_sessions
        self._db: sqlite3.Connection | None = None
        self._lock = threading.Lock()

    def open(self) -> None:
        if self._db is not None:
            return
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.db_path, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.executescript(
            """
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                bot_name TEXT,
                bot_instance TEXT,
                pipeline_name TEXT,
                tags_json TEXT,
                started_at_ns INTEGER,
                ended_at_ns INTEGER,
                duration_ms REAL,
                event_count INTEGER NOT NULL DEFAULT 0,
                turn_count INTEGER NOT NULL DEFAULT 0,
                last_seq INTEGER NOT NULL DEFAULT 0,
                frame_count INTEGER NOT NULL DEFAULT 0,
                dropped_telemetry INTEGER NOT NULL DEFAULT 0,
                topology_json TEXT,
                processor_states_json TEXT,
                bye_json TEXT
            );
            CREATE TABLE IF NOT EXISTS turns (
                session_id TEXT NOT NULL,
                turn_id INTEGER NOT NULL,
                phase TEXT,
                user_interim TEXT,
                user_final TEXT,
                llm_text TEXT,
                tts_text TEXT,
                interrupted INTEGER NOT NULL DEFAULT 0,
                milestones_json TEXT,
                PRIMARY KEY (session_id, turn_id)
            );
            CREATE INDEX IF NOT EXISTS idx_sessions_started
                ON sessions (started_at_ns DESC, session_id DESC);
            """
        )
        connection.commit()
        self._db = connection
        self._close_orphaned_sessions()

    def _close_orphaned_sessions(self) -> None:
        """上次进程退出时仍标记为活跃的会话收口，避免占满历史名额。"""
        assert self._db is not None
        rows = self._db.execute(
            "SELECT session_id, started_at_ns, event_count, turn_count, frame_count, dropped_telemetry FROM sessions WHERE status = 'active'"
        ).fetchall()
        if not rows:
            return
        now = time.time_ns()
        for row in rows:
            started = row["started_at_ns"]
            duration = None if started is None else (now - started) / 1_000_000
            bye = {
                "reason": "server_restart",
                "duration_ms": duration,
                "total_turns": row["turn_count"],
                "total_frames": row["frame_count"],
                "dropped_telemetry": row["dropped_telemetry"],
            }
            self._db.execute(
                """
                UPDATE sessions
                SET status = 'ended',
                    ended_at_ns = ?,
                    duration_ms = COALESCE(duration_ms, ?),
                    bye_json = COALESCE(bye_json, ?)
                WHERE session_id = ? AND status = 'active'
                """,
                (now, duration, json.dumps(bye, ensure_ascii=False), row["session_id"]),
            )
        self._db.commit()

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def commit_event(self, snapshot: dict[str, Any], event: dict[str, Any]) -> list[str]:
        with self._lock:
            self._require()
            self._append_jsonl(snapshot["session_id"], event)
            self._upsert(snapshot)
            deleted = self._prune()
            assert self._db is not None
            self._db.commit()
            return deleted

    def list_sessions(self, *, status: str, limit: int, offset: int) -> dict[str, Any]:
        with self._lock:
            self._require()
            where = ""
            params: list[Any] = []
            if status != "all":
                where = "WHERE status = ?"
                params.append(status)
            assert self._db is not None
            total = self._db.execute(f"SELECT COUNT(*) AS n FROM sessions {where}", params).fetchone()["n"]
            rows = self._db.execute(
                f"""
                SELECT * FROM sessions
                {where}
                ORDER BY started_at_ns DESC, session_id DESC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()
            return {
                "items": [self._list_item(row) for row in rows],
                "total": total,
                "limit": limit,
                "offset": offset,
            }

    def load_detail(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._require()
            assert self._db is not None
            row = self._db.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
            if row is None:
                return None
            turns = self._db.execute(
                "SELECT * FROM turns WHERE session_id = ? ORDER BY turn_id ASC",
                (session_id,),
            ).fetchall()
            return self._detail(row, turns)

    def read_events(
        self,
        session_id: str,
        *,
        from_seq: int,
        limit: int,
        turn_id: int | None,
        categories: set[str] | None,
    ) -> dict[str, Any] | None:
        with self._lock:
            self._require()
            assert self._db is not None
            exists = self._db.execute(
                "SELECT 1 FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if exists is None:
                return None
            path = self.session_path(session_id)
            matches: list[dict[str, Any]] = []
            has_more = False
            next_seq = None
            if path.is_file():
                with path.open("r", encoding="utf-8") as handle:
                    for line in handle:
                        if not line.strip():
                            continue
                        event = json.loads(line)
                        seq = event.get("seq")
                        if not isinstance(seq, int) or seq < from_seq:
                            continue
                        if not self._matches(event, turn_id, categories):
                            continue
                        if len(matches) >= limit:
                            has_more = True
                            next_seq = seq
                            break
                        matches.append(event)
            return {
                "session_id": session_id,
                "from_seq": from_seq,
                "limit": limit,
                "events": matches,
                "next_seq": next_seq,
                "has_more": has_more,
            }

    def session_path(self, session_id: str) -> Path:
        return self.sessions_dir / f"{session_id}.jsonl"

    def _require(self) -> None:
        if self._db is None:
            raise RuntimeError("recording store is not open")

    def _append_jsonl(self, session_id: str, event: dict[str, Any]) -> None:
        path = self.session_path(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
            handle.flush()

    def _upsert(self, snapshot: dict[str, Any]) -> None:
        assert self._db is not None
        stats = snapshot["stats"]
        session_id = snapshot["session_id"]
        self._db.execute(
            """
            INSERT INTO sessions (
                session_id, status, bot_name, bot_instance, pipeline_name, tags_json,
                started_at_ns, ended_at_ns, duration_ms, event_count, turn_count, last_seq,
                frame_count, dropped_telemetry, topology_json, processor_states_json, bye_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                status = excluded.status,
                bot_name = excluded.bot_name,
                bot_instance = excluded.bot_instance,
                pipeline_name = excluded.pipeline_name,
                tags_json = excluded.tags_json,
                started_at_ns = excluded.started_at_ns,
                ended_at_ns = excluded.ended_at_ns,
                duration_ms = excluded.duration_ms,
                event_count = excluded.event_count,
                turn_count = excluded.turn_count,
                last_seq = excluded.last_seq,
                frame_count = excluded.frame_count,
                dropped_telemetry = excluded.dropped_telemetry,
                topology_json = excluded.topology_json,
                processor_states_json = excluded.processor_states_json,
                bye_json = excluded.bye_json
            """,
            (
                session_id,
                snapshot["status"],
                snapshot.get("bot_name") or "",
                snapshot.get("bot_instance") or "",
                snapshot.get("pipeline_name") or "",
                json.dumps(snapshot.get("tags") or {}, ensure_ascii=False),
                snapshot.get("started_at_ns"),
                snapshot.get("ended_at_ns"),
                snapshot.get("duration_ms"),
                stats["event_count"],
                stats["total_turns"],
                stats["last_seq"],
                stats["total_frames"],
                stats["dropped_telemetry"],
                json.dumps(snapshot.get("topology") or {}, ensure_ascii=False),
                json.dumps(snapshot.get("processor_states") or {}, ensure_ascii=False),
                None if snapshot.get("bye") is None else json.dumps(snapshot["bye"], ensure_ascii=False),
            ),
        )
        self._db.execute("DELETE FROM turns WHERE session_id = ?", (session_id,))
        for turn in snapshot.get("turns") or []:
            self._db.execute(
                """
                INSERT INTO turns (
                    session_id, turn_id, phase, user_interim, user_final,
                    llm_text, tts_text, interrupted, milestones_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    turn["turn_id"],
                    turn.get("phase"),
                    turn.get("user_interim") or "",
                    turn.get("user_final") or "",
                    turn.get("llm_text") or "",
                    turn.get("tts_text") or "",
                    1 if turn.get("interrupted") else 0,
                    json.dumps(turn.get("milestones_ms") or {}, ensure_ascii=False),
                ),
            )

    def _prune(self) -> list[str]:
        assert self._db is not None
        rows = self._db.execute(
            "SELECT session_id, status FROM sessions ORDER BY started_at_ns ASC, session_id ASC"
        ).fetchall()
        active = [row for row in rows if row["status"] == "active"]
        ended = [row for row in rows if row["status"] != "active"]
        overflow = len(active) + len(ended) - self.max_sessions
        if overflow <= 0:
            return []
        victims = [row["session_id"] for row in ended[:overflow]]
        for session_id in victims:
            self._delete(session_id)
        return victims

    def _delete(self, session_id: str) -> None:
        assert self._db is not None
        self.session_path(session_id).unlink(missing_ok=True)
        self._db.execute("DELETE FROM turns WHERE session_id = ?", (session_id,))
        self._db.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))

    @staticmethod
    def _matches(event: dict[str, Any], turn_id: int | None, categories: set[str] | None) -> bool:
        payload = event.get("payload") or {}
        if turn_id is not None and payload.get("turn_id") != turn_id:
            return False
        if categories is not None and payload.get("category") not in categories:
            return False
        return True

    @staticmethod
    def _list_item(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "session_id": row["session_id"],
            "status": row["status"],
            "bot_name": row["bot_name"] or "",
            "bot_instance": row["bot_instance"] or "",
            "pipeline_name": row["pipeline_name"] or "",
            "tags": json.loads(row["tags_json"] or "{}"),
            "started_at_ns": row["started_at_ns"],
            "ended_at_ns": row["ended_at_ns"],
            "duration_ms": row["duration_ms"],
            "event_count": row["event_count"],
            "turn_count": row["turn_count"],
            "last_seq": row["last_seq"],
        }

    @classmethod
    def _detail(cls, row: sqlite3.Row, turns: list[sqlite3.Row]) -> dict[str, Any]:
        item = cls._list_item(row)
        item.update(
            {
                "topology": json.loads(row["topology_json"] or "{}"),
                "processor_states": json.loads(row["processor_states_json"] or "{}"),
                "turns": [
                    {
                        "turn_id": turn["turn_id"],
                        "phase": turn["phase"],
                        "user_interim": turn["user_interim"] or "",
                        "user_final": turn["user_final"] or "",
                        "llm_text": turn["llm_text"] or "",
                        "tts_text": turn["tts_text"] or "",
                        "interrupted": bool(turn["interrupted"]),
                        "milestones_ms": json.loads(turn["milestones_json"] or "{}"),
                    }
                    for turn in turns
                ],
                "stats": {
                    "event_count": row["event_count"],
                    "last_seq": row["last_seq"],
                    "total_frames": row["frame_count"],
                    "total_turns": row["turn_count"],
                    "dropped_telemetry": row["dropped_telemetry"],
                },
                "bye": None if row["bye_json"] is None else json.loads(row["bye_json"]),
            }
        )
        return item
