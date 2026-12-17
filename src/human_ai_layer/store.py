"""Local SQLite WAL persistence for redacted ambient events and CommonGround state."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from typing import Any

from .protocol import AmbientEvent, CommonGroundSnapshot


class CommonGroundStore:
    """Lightweight WAL-mode SQLite store with deterministic connection closing."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ambient_events (
                    event_id TEXT PRIMARY KEY,
                    ts REAL NOT NULL,
                    source TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    privacy TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS common_ground_kv (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ambient_ts ON ambient_events(ts DESC)"
            )
            conn.commit()

    def record_event(self, event: AmbientEvent) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO ambient_events
                    (event_id, ts, source, kind, privacy, summary, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.timestamp,
                    event.source,
                    event.kind,
                    event.privacy.value,
                    event.summary,
                    json.dumps(event.payload, ensure_ascii=False),
                ),
            )
            conn.commit()

    def recent_events(self, limit: int = 20) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT event_id, ts, source, kind, privacy, summary, payload_json
                FROM ambient_events
                ORDER BY ts DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        out = []
        for row in reversed(rows):
            out.append(
                {
                    "event_id": row[0],
                    "timestamp": row[1],
                    "source": row[2],
                    "kind": row[3],
                    "privacy": row[4],
                    "summary": row[5],
                    "payload": json.loads(row[6]),
                }
            )
        return out

    def save_snapshot(self, snapshot: CommonGroundSnapshot) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO common_ground_kv (key, value_json, updated_at)
                VALUES (?, ?, ?)
                """,
                (
                    "latest_snapshot",
                    json.dumps(snapshot.to_dict(), ensure_ascii=False),
                    snapshot.updated_at,
                ),
            )
            conn.commit()

    def load_snapshot(self) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT value_json FROM common_ground_kv WHERE key = ?",
                ("latest_snapshot",),
            ).fetchone()
        return json.loads(row[0]) if row else None
