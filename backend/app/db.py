"""SQLite access layer.

Single connection, single writer lock, WAL mode. All calls hop to a worker thread so
the asyncio event loop never blocks on disk. Writes commit immediately: a `kill -9`
must leave exactly the same resumable state as a graceful shutdown.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

# Columns added after the first release, applied to existing databases on connect.
ADDITIVE_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("harness_state", "last_boot_at", "TEXT"),
)


def utcnow() -> str:
    """Timestamps are ISO-8601 UTC strings everywhere, so they sort lexicographically."""
    return datetime.now(timezone.utc).isoformat()


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = await asyncio.to_thread(
            sqlite3.connect, str(self.path), 30.0, 0, "DEFERRED", False
        )
        conn.row_factory = sqlite3.Row
        self._conn = conn
        await asyncio.to_thread(self._apply_schema)

    def _apply_schema(self) -> None:
        assert self._conn is not None
        self._conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        # CREATE TABLE IF NOT EXISTS will not add columns to an existing database.
        for table, column, ddl in ADDITIVE_COLUMNS:
            self._add_column_if_missing(table, column, ddl)
        self._conn.commit()

    def _add_column_if_missing(self, table: str, column: str, ddl: str) -> None:
        assert self._conn is not None
        existing = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    async def close(self) -> None:
        if self._conn is not None:
            conn, self._conn = self._conn, None
            await asyncio.to_thread(conn.close)

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    # --- primitives -----------------------------------------------------------

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run a write and return lastrowid."""
        async with self._lock:
            return await asyncio.to_thread(self._execute_sync, sql, params)

    def _execute_sync(self, sql: str, params: Sequence[Any]) -> int:
        cur = self.conn.execute(sql, params)
        self.conn.commit()
        return int(cur.lastrowid or 0)

    async def execute_many(self, statements: Iterable[tuple[str, Sequence[Any]]]) -> None:
        """Run several writes inside one transaction so they commit atomically."""
        batch = list(statements)
        async with self._lock:
            await asyncio.to_thread(self._execute_many_sync, batch)

    def _execute_many_sync(self, batch: list[tuple[str, Sequence[Any]]]) -> None:
        try:
            for sql, params in batch:
                self.conn.execute(sql, params)
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    async def fetch_all(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return await asyncio.to_thread(self._fetch_all_sync, sql, params)

    def _fetch_all_sync(self, sql: str, params: Sequence[Any]) -> list[sqlite3.Row]:
        return list(self.conn.execute(sql, params).fetchall())

    async def fetch_one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        rows = await self.fetch_all(sql, params)
        return rows[0] if rows else None

    async def fetch_value(self, sql: str, params: Sequence[Any] = (), default: Any = None) -> Any:
        row = await self.fetch_one(sql, params)
        if row is None:
            return default
        value = row[0]
        return default if value is None else value


def row_to_dict(row: sqlite3.Row | None, json_fields: Sequence[str] = ()) -> dict[str, Any] | None:
    if row is None:
        return None
    data = dict(row)
    for field in json_fields:
        if field in data and isinstance(data[field], str):
            try:
                data[field] = json.loads(data[field])
            except (json.JSONDecodeError, TypeError):
                pass
    return data


def rows_to_dicts(rows: Sequence[sqlite3.Row], json_fields: Sequence[str] = ()) -> list[dict[str, Any]]:
    return [d for d in (row_to_dict(r, json_fields) for r in rows) if d is not None]
