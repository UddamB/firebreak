"""An append-only event log per incident, stored in SQLite.

The log is what the UI renders and the checkpointer is what the graph resumes from. Both survive a
restart. The log also decides what an incident may do next: see ``IncidentService``.
"""

from __future__ import annotations

import json
import time
from typing import Any

import aiosqlite

type Event = dict[str, Any]

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id TEXT PRIMARY KEY, scenario_id TEXT NOT NULL, seed INTEGER NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    incident_id TEXT NOT NULL REFERENCES incidents(id),
    seq INTEGER NOT NULL,
    at REAL NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (incident_id, seq)
);
"""


class EventStore:
    def __init__(self, conn: aiosqlite.Connection) -> None:
        self._conn = conn

    @classmethod
    async def open(cls, path: str) -> EventStore:
        conn = await aiosqlite.connect(path)
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.executescript(SCHEMA)
        await conn.commit()
        return cls(conn)

    async def close(self) -> None:
        await self._conn.close()

    async def create(self, incident_id: str, scenario_id: str, seed: int) -> None:
        await self._conn.execute(
            "INSERT INTO incidents VALUES (?, ?, ?, ?)",
            (incident_id, scenario_id, seed, time.time()),
        )
        await self._conn.commit()

    async def incidents(self) -> list[str]:
        async with self._conn.execute("SELECT id FROM incidents ORDER BY created_at") as cur:
            return [row[0] async for row in cur]

    async def append(self, incident_id: str, body: Event) -> None:
        await self._conn.execute(
            """INSERT INTO events SELECT ?, COALESCE(MAX(seq), 0) + 1, ?, ?
               FROM events WHERE incident_id = ?""",
            (incident_id, time.time(), json.dumps(body), incident_id),
        )
        await self._conn.commit()

    async def read(self, incident_id: str, after: int = 0) -> list[Event]:
        query = "SELECT seq, at, body FROM events WHERE incident_id = ? AND seq > ? ORDER BY seq"
        async with self._conn.execute(query, (incident_id, after)) as cur:
            return [{**json.loads(body), "seq": seq, "at": at} async for seq, at, body in cur]

    async def truncate(self, incident_id: str, after: int) -> None:
        await self._conn.execute(
            "DELETE FROM events WHERE incident_id = ? AND seq > ?", (incident_id, after)
        )
        await self._conn.commit()
