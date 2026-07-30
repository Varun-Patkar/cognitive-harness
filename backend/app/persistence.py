"""The durability contract.

Nothing the harness needs in order to resume may live only in memory. Every mutation
here writes through to SQLite immediately, so a hard kill and a graceful shutdown leave
the agent in the same state.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .db import Database, parse_ts, row_to_dict, rows_to_dicts, utcnow
from .events import ALL_STREAMS

DORMANT = "DORMANT"
IDLE_THINKING = "IDLE_THINKING"
ACTIVE = "ACTIVE"

EMPTY_SELF_MODEL: dict[str, Any] = {
    "identity": "unknown",
    "current_goals": [],
    "beliefs": {},
    "uncertainties": [],
    "recent_failures": [],
    "recent_successes": [],
    "long_running_questions": [],
    "behavioural_tendencies": [],
    "limitations": [],
}

EMPTY_PERSON_MODEL: dict[str, Any] = {
    "name": "unknown",
    "what_they_seem_to_want": "unknown",
    "communication_style": "unknown",
    "apparent_knowledge": [],
    "apparent_interests": [],
    "open_questions_about_them": [],
    "their_likely_view_of_me": "unknown",
    "confidence": 0.0,
}


@dataclass
class HarnessState:
    generation: int
    born_at: str
    lifecycle_mode: str
    last_user_activity_at: str | None
    last_tick_at: str | None
    last_boot_at: str | None
    shutdown_at: str | None
    chat_model: str | None
    embed_model: str | None
    context_length: int
    global_paused: bool
    paused_streams: list[str]
    tokens_this_hour: int
    hour_bucket: str | None

    @property
    def crashed_last_run(self) -> bool:
        """A previous process booted but never wrote a shutdown marker.

        Only meaningful at boot: once this process marks itself running, it reads true.
        """
        return self.last_boot_at is not None and self.shutdown_at is None

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class StreamState:
    stream: str
    subsession_id: int | None
    tokens_used: int
    status: str
    suspended_payload: dict[str, Any] | None
    next_tick_at: str | None
    backoff_step: int

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


class StateStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    # --- harness state --------------------------------------------------------

    async def ensure_initialised(self, context_length: int) -> HarnessState:
        row = await self.db.fetch_one("SELECT * FROM harness_state WHERE id = 1")
        if row is None:
            now = utcnow()
            await self.db.execute(
                """
                INSERT INTO harness_state (id, generation, born_at, lifecycle_mode, context_length)
                VALUES (1, 1, ?, ?, ?)
                """,
                (now, DORMANT, context_length),
            )
            await self.seed_blank_models()
        for stream in ALL_STREAMS:
            await self.db.execute(
                "INSERT OR IGNORE INTO stream_state (stream, updated_at) VALUES (?, ?)",
                (stream, utcnow()),
            )
        return await self.get_harness_state()

    async def seed_blank_models(self) -> None:
        """A new generation starts as a genuine blank: it knows nothing about itself or anyone."""
        now = utcnow()
        await self.db.execute(
            "INSERT INTO self_model (version, data, reason, created_at) VALUES (1, ?, ?, ?)",
            (json.dumps(EMPTY_SELF_MODEL), "initial", now),
        )
        await self.db.execute(
            "INSERT INTO person_model (person_key, version, data, reason, created_at)"
            " VALUES ('user', 1, ?, ?, ?)",
            (json.dumps(EMPTY_PERSON_MODEL), "initial", now),
        )

    async def get_harness_state(self) -> HarnessState:
        row = await self.db.fetch_one("SELECT * FROM harness_state WHERE id = 1")
        if row is None:
            raise RuntimeError("harness_state missing; call ensure_initialised first")
        data = row_to_dict(row, ("paused_streams",)) or {}
        return HarnessState(
            generation=int(data["generation"]),
            born_at=data["born_at"],
            lifecycle_mode=data["lifecycle_mode"],
            last_user_activity_at=data["last_user_activity_at"],
            last_tick_at=data["last_tick_at"],
            last_boot_at=data["last_boot_at"],
            shutdown_at=data["shutdown_at"],
            chat_model=data["chat_model"],
            embed_model=data["embed_model"],
            context_length=int(data["context_length"]),
            global_paused=bool(data["global_paused"]),
            paused_streams=list(data.get("paused_streams") or []),
            tokens_this_hour=int(data["tokens_this_hour"]),
            hour_bucket=data["hour_bucket"],
        )

    async def update_harness(self, **fields: Any) -> None:
        if not fields:
            return
        if "paused_streams" in fields:
            fields["paused_streams"] = json.dumps(fields["paused_streams"])
        if "global_paused" in fields:
            fields["global_paused"] = int(bool(fields["global_paused"]))
        assignments = ", ".join(f"{key} = ?" for key in fields)
        await self.db.execute(
            f"UPDATE harness_state SET {assignments} WHERE id = 1", list(fields.values())
        )

    async def mark_user_activity(self) -> None:
        await self.update_harness(last_user_activity_at=utcnow(), shutdown_at=None)

    async def mark_shutdown(self) -> None:
        await self.update_harness(shutdown_at=utcnow(), lifecycle_mode=DORMANT)

    async def clear_shutdown(self) -> None:
        """Mark this process as running; the marker is what makes a crash detectable."""
        await self.update_harness(shutdown_at=None, last_boot_at=utcnow())

    # --- token governor -------------------------------------------------------

    async def record_usage(
        self, stream: str, model: str, prompt_tokens: int, completion_tokens: int, latency_ms: int
    ) -> None:
        now = datetime.now(timezone.utc)
        bucket = now.strftime("%Y-%m-%dT%H")
        state = await self.get_harness_state()
        running = state.tokens_this_hour if state.hour_bucket == bucket else 0
        await self.db.execute_many(
            [
                (
                    "INSERT INTO usage_log (stream, model, prompt_tokens, completion_tokens,"
                    " latency_ms, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (stream, model, prompt_tokens, completion_tokens, latency_ms, utcnow()),
                ),
                (
                    "UPDATE harness_state SET tokens_this_hour = ?, hour_bucket = ? WHERE id = 1",
                    (running + prompt_tokens + completion_tokens, bucket),
                ),
            ]
        )

    async def hourly_tokens(self) -> int:
        state = await self.get_harness_state()
        bucket = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
        return state.tokens_this_hour if state.hour_bucket == bucket else 0

    # --- per-stream state -----------------------------------------------------

    async def get_stream_state(self, stream: str) -> StreamState:
        row = await self.db.fetch_one("SELECT * FROM stream_state WHERE stream = ?", (stream,))
        data = row_to_dict(row, ("suspended_payload",)) or {"stream": stream}
        return StreamState(
            stream=stream,
            subsession_id=data.get("subsession_id"),
            tokens_used=int(data.get("tokens_used") or 0),
            status=data.get("status") or "idle",
            suspended_payload=data.get("suspended_payload"),
            next_tick_at=data.get("next_tick_at"),
            backoff_step=int(data.get("backoff_step") or 0),
        )

    async def all_stream_states(self) -> list[StreamState]:
        return [await self.get_stream_state(s) for s in ALL_STREAMS]

    async def update_stream(self, stream: str, **fields: Any) -> None:
        if "suspended_payload" in fields and fields["suspended_payload"] is not None:
            fields["suspended_payload"] = json.dumps(fields["suspended_payload"])
        fields["updated_at"] = utcnow()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        await self.db.execute(
            f"UPDATE stream_state SET {assignments} WHERE stream = ?",
            [*fields.values(), stream],
        )

    # --- self / person models -------------------------------------------------

    async def get_self_model(self) -> dict[str, Any]:
        row = await self.db.fetch_one("SELECT * FROM self_model ORDER BY version DESC LIMIT 1")
        data = row_to_dict(row, ("data",))
        return dict(data["data"]) if data else dict(EMPTY_SELF_MODEL)

    async def save_self_model(self, data: dict[str, Any], reason: str) -> int:
        version = int(await self.db.fetch_value("SELECT MAX(version) FROM self_model", default=0)) + 1
        await self.db.execute(
            "INSERT INTO self_model (version, data, reason, created_at) VALUES (?, ?, ?, ?)",
            (version, json.dumps(data), reason, utcnow()),
        )
        return version

    async def get_person_model(self, person_key: str = "user") -> dict[str, Any]:
        row = await self.db.fetch_one(
            "SELECT * FROM person_model WHERE person_key = ? ORDER BY version DESC LIMIT 1",
            (person_key,),
        )
        data = row_to_dict(row, ("data",))
        return dict(data["data"]) if data else dict(EMPTY_PERSON_MODEL)

    async def save_person_model(
        self, data: dict[str, Any], reason: str, person_key: str = "user"
    ) -> int:
        version = int(
            await self.db.fetch_value(
                "SELECT MAX(version) FROM person_model WHERE person_key = ?", (person_key,), default=0
            )
        ) + 1
        await self.db.execute(
            "INSERT INTO person_model (person_key, version, data, reason, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (person_key, version, json.dumps(data), reason, utcnow()),
        )
        return version

    async def model_history(self, table: str, limit: int = 50) -> list[dict[str, Any]]:
        if table not in {"self_model", "person_model"}:
            raise ValueError("unknown model table")
        rows = await self.db.fetch_all(
            f"SELECT * FROM {table} ORDER BY version DESC LIMIT ?", (limit,)
        )
        return rows_to_dicts(rows, ("data",))

    # --- messages the agent decided to volunteer ------------------------------

    async def queue_message(self, content: str, origin_event_id: int | None) -> int:
        return await self.db.execute(
            "INSERT INTO pending_messages (content, origin_event_id, created_at) VALUES (?, ?, ?)",
            (content, origin_event_id, utcnow()),
        )

    async def undelivered_messages(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            "SELECT * FROM pending_messages WHERE delivered_at IS NULL ORDER BY id ASC"
        )
        return rows_to_dicts(rows)

    async def mark_delivered(self, ids: list[int]) -> None:
        if not ids:
            return
        now = utcnow()
        await self.db.execute_many(
            [("UPDATE pending_messages SET delivered_at = ? WHERE id = ?", (now, i)) for i in ids]
        )


def elapsed_description(since: str | None, now: datetime | None = None) -> str:
    """Human phrasing of a time gap; the agent is always told how long it has been away."""
    moment = parse_ts(since)
    if moment is None:
        return "an unknown amount of time"
    delta: timedelta = (now or datetime.now(timezone.utc)) - moment
    seconds = int(delta.total_seconds())
    if seconds < 90:
        return f"{max(seconds, 0)} seconds"
    if seconds < 5400:
        return f"{seconds // 60} minutes"
    if seconds < 172800:
        return f"{seconds // 3600} hours"
    return f"{seconds // 86400} days"
