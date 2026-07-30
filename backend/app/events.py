"""Cognitive event log and broadcast bus.

Every thought any stream produces becomes a durable, provenance-linked row before it is
mirrored to observers. The bus exists purely for the operator: no prompt mentions it and
no tool can reach it, so the agent has no way to know it is watched.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Sequence

from .db import Database, rows_to_dicts, utcnow

# Stream identifiers, used as primary keys in stream_state.
FOREGROUND = "foreground"
PERSON = "person"
BACKGROUND = "background"
SELFMODEL = "selfmodel"
CONSOLIDATION = "consolidation"
SYSTEM = "system"

ALL_STREAMS = (FOREGROUND, PERSON, BACKGROUND, SELFMODEL, CONSOLIDATION)

EVENT_JSON_FIELDS = ("detail", "source_ids")


@dataclass
class CognitiveEvent:
    stream: str
    type: str
    content: str
    detail: dict[str, Any] | None = None
    parent_id: int | None = None
    source_ids: list[int] = field(default_factory=list)
    confidence: float = 0.5
    importance: float = 0.5
    subsession_id: int | None = None
    id: int | None = None
    created_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "stream": self.stream,
            "type": self.type,
            "content": self.content,
            "detail": self.detail,
            "parent_id": self.parent_id,
            "source_ids": self.source_ids,
            "confidence": self.confidence,
            "importance": self.importance,
            "subsession_id": self.subsession_id,
            "created_at": self.created_at,
        }


class EventBus:
    """Fan-out to observer WebSockets. Lossy by design: a slow observer is dropped
    rather than allowed to stall cognition."""

    def __init__(self, queue_size: int = 500) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._queue_size = queue_size

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._queue_size)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)

    def publish(self, channel: str, payload: dict[str, Any]) -> None:
        message = {"channel": channel, "at": utcnow(), "payload": payload}
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                self._subscribers.discard(queue)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)


class EventLog:
    """Durable append-only store for cognitive events, plus the mirror publish."""

    def __init__(self, db: Database, bus: EventBus) -> None:
        self.db = db
        self.bus = bus

    async def append(self, event: CognitiveEvent) -> CognitiveEvent:
        event.created_at = event.created_at or utcnow()
        event.id = await self.db.execute(
            """
            INSERT INTO cognitive_events
                (stream, type, content, detail, parent_id, source_ids,
                 confidence, importance, subsession_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.stream,
                event.type,
                event.content,
                json.dumps(event.detail) if event.detail is not None else None,
                event.parent_id,
                json.dumps(event.source_ids),
                event.confidence,
                event.importance,
                event.subsession_id,
                event.created_at,
            ),
        )
        self.bus.publish("event", event.to_dict())
        return event

    async def recent(self, limit: int = 100, stream: str | None = None) -> list[dict[str, Any]]:
        if stream:
            rows = await self.db.fetch_all(
                "SELECT * FROM cognitive_events WHERE stream = ? ORDER BY id DESC LIMIT ?",
                (stream, limit),
            )
        else:
            rows = await self.db.fetch_all(
                "SELECT * FROM cognitive_events ORDER BY id DESC LIMIT ?", (limit,)
            )
        return list(reversed(rows_to_dicts(rows, EVENT_JSON_FIELDS)))

    async def since(self, after_id: int, limit: int = 500) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            "SELECT * FROM cognitive_events WHERE id > ? ORDER BY id ASC LIMIT ?",
            (after_id, limit),
        )
        return rows_to_dicts(rows, EVENT_JSON_FIELDS)

    async def get(self, event_id: int) -> dict[str, Any] | None:
        rows = await self.db.fetch_all("SELECT * FROM cognitive_events WHERE id = ?", (event_id,))
        found = rows_to_dicts(rows, EVENT_JSON_FIELDS)
        return found[0] if found else None

    async def provenance(self, event_id: int, max_nodes: int = 200) -> dict[str, Any]:
        """Walk parent and source links backwards so an idea can be traced to its origin."""
        nodes: dict[int, dict[str, Any]] = {}
        edges: list[dict[str, Any]] = []
        frontier = [event_id]
        seen: set[int] = set()

        while frontier and len(nodes) < max_nodes:
            current = frontier.pop(0)
            if current in seen:
                continue
            seen.add(current)
            node = await self.get(current)
            if node is None:
                continue
            nodes[current] = node
            if node.get("parent_id"):
                edges.append({"from": node["parent_id"], "to": current, "kind": "parent"})
                frontier.append(int(node["parent_id"]))
            for source in node.get("source_ids") or []:
                if isinstance(source, int):
                    edges.append({"from": source, "to": current, "kind": "source"})
                    frontier.append(source)

        return {"root": event_id, "nodes": list(nodes.values()), "edges": edges}


async def log_system_event(
    log: EventLog, type_: str, content: str, detail: dict[str, Any] | None = None
) -> CognitiveEvent:
    """Harness-level milestones (boot, rollover, pause). Never shown to the agent."""
    return await log.append(
        CognitiveEvent(stream=SYSTEM, type=type_, content=content, detail=detail, importance=0.3)
    )


def json_or_none(value: Any) -> str | None:
    return None if value is None else json.dumps(value)


def parse_json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []
    return []


def normalise_source_ids(values: Sequence[Any] | None) -> list[int]:
    return [int(v) for v in (values or []) if isinstance(v, (int, float)) or str(v).isdigit()]
