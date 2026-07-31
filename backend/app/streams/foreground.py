"""Foreground stream: the conversation itself."""

from __future__ import annotations

from typing import Any

from ..events import FOREGROUND
from ..graph import format_graph
from ..memory import format_memories
from ..persistence import elapsed_description
from ..prompts import foreground_prompt
from ..schemas import FOREGROUND_SCHEMA, coerce_foreground
from .base import Stream


class ForegroundStream(Stream):
    name = FOREGROUND

    async def respond(self, message: str) -> dict[str, Any]:
        state = await self.ctx.state.get_harness_state()
        self_model = await self.ctx.state.get_self_model()
        person_model = await self.ctx.state.get_person_model()
        elapsed = elapsed_description(state.last_user_activity_at)

        memories = await self.ctx.memory.retrieve(message)
        user_block = message
        if memories:
            user_block = f"{message}\n\n[what surfaced in your memory]\n{format_memories(memories)}"

        concept_ids = await self.ctx.graph.concepts_for_memories([m["id"] for m in memories])
        graph_view = format_graph(await self.ctx.graph.neighbourhood(concept_ids))

        parsed, raw, meta = await self.call(
            system=foreground_prompt(self_model, person_model, elapsed, graph_view),
            user=user_block,
            schema=FOREGROUND_SCHEMA,
            coerce=coerce_foreground,
            desired_output=700,
            temperature=0.85,
            seed_blocks=[],
        )

        reply = parsed["reply"] or raw
        event = await self.emit(
            "reply",
            reply,
            detail={"internal_note": parsed["internal_note"], "usage": meta},
            source_ids=[m["id"] for m in memories],
            confidence=parsed["confidence"],
            importance=0.6,
        )

        stored: list[int] = []
        for fact in parsed["worth_remembering"]:
            memory_id = await self.ctx.memory.store(
                fact, kind="episodic", importance=0.6, source_event_id=event.id,
                concepts=parsed["concepts"], links=parsed["links"],
            )
            if memory_id:
                stored.append(memory_id)
        if not stored:
            # Nothing was worth keeping verbatim, but what it was about still is.
            await self.ctx.graph.ingest(parsed["concepts"], parsed["links"], source_event_id=event.id)

        if parsed["internal_note"]:
            await self.emit(
                "internal_note", parsed["internal_note"], parent_id=event.id, importance=0.4
            )

        return {
            "reply": reply,
            "event_id": event.id,
            "recalled": memories,
            "stored_memory_ids": stored,
            "internal_note": parsed["internal_note"],
            "usage": meta,
        }
