"""Background stream: keeps thinking when nothing is being asked.

This is where the serendipity mechanism lives. A weakly-related memory is surfaced
alongside the relevant ones and cheaply tested for a real connection. Almost always there
isn't one, and that cheap "no" is what makes the occasional "yes" worth having.
"""

from __future__ import annotations

from typing import Any

from ..events import BACKGROUND
from ..memory import format_memories
from ..prompts import background_prompt, weak_link_prompt
from ..schemas import BACKGROUND_SCHEMA, WEAK_LINK_SCHEMA, coerce_background, coerce_weak_link
from .base import Stream


class BackgroundStream(Stream):
    name = BACKGROUND

    async def tick(self) -> dict[str, Any] | None:
        state = await self.ctx.state.get_stream_state(self.name)
        suspended = (state.suspended_payload or {}).get("thought")
        seed = suspended or await self._find_seed()
        if not seed:
            await self.emit("idle", "Nothing to think about yet.", importance=0.05)
            return None

        memories = await self.ctx.memory.retrieve(seed)
        weak = next((m for m in memories if m.get("relation") in {"weak", "random"}), None)
        weak_finding = await self._test_weak_link(seed, weak) if weak else None

        surfaced = format_memories(memories)
        if weak_finding and weak_finding["connection_found"]:
            surfaced += f"\n\n[a connection you already noticed] {weak_finding['connection']}"

        self_model = await self.ctx.state.get_self_model()
        parsed, _raw, meta = await self.call(
            system=background_prompt(self_model, surfaced, suspended),
            user=f"Continue from here:\n{seed}",
            schema=BACKGROUND_SCHEMA,
            coerce=coerce_background,
            desired_output=750,
            temperature=0.95,
        )

        if not parsed["thought"]:
            await self.emit("empty", "Produced no usable thought this pass.", importance=0.05)
            return None

        parent = await self.last_event(("thought", "insight", "association"))
        event = await self.emit(
            parsed["kind"] if parsed["kind"] != "continuation" else "thought",
            parsed["thought"],
            detail={**parsed, "usage": meta},
            parent_id=int(parent["id"]) if parent and suspended else None,
            source_ids=[m["id"] for m in memories],
            confidence=parsed["expected_gain"],
            importance=parsed["novelty"],
        )

        if parsed["novelty"] >= 0.6:
            await self.ctx.memory.store(
                parsed["thought"],
                kind="question" if parsed["kind"] == "question" else "semantic",
                importance=parsed["novelty"],
                source_event_id=event.id,
                associate_with=[m["id"] for m in memories],
            )

        # Stopping criterion: a thought rests when another pass would not move it.
        keep_going = parsed["worth_pursuing"] and parsed["expected_gain"] >= 0.25
        await self.checkpoint(
            suspended_payload={"thought": parsed["thought"], "event_id": event.id} if keep_going else None,
            status="suspended" if keep_going else "idle",
        )
        if not keep_going:
            await self.emit(
                "rest", "Further thought here is unlikely to change anything.",
                parent_id=event.id, importance=0.2,
            )

        if parsed["tell_user"] and parsed["message_to_user"]:
            await self.ctx.state.queue_message(parsed["message_to_user"], event.id)
            self.ctx.bus.publish("queued_message", {"content": parsed["message_to_user"], "origin": event.id})

        return {"event_id": event.id, **parsed}

    async def _test_weak_link(self, seed: str, weak: dict[str, Any]) -> dict[str, Any] | None:
        """A deliberately cheap check, because the honest answer is usually 'nothing'."""
        try:
            parsed, _raw, _meta = await self.call(
                system=weak_link_prompt(),
                user=f"Concept A (currently active):\n{seed}\n\nConcept B (surfaced):\n{weak['content']}",
                schema=WEAK_LINK_SCHEMA,
                coerce=coerce_weak_link,
                desired_output=300,
                temperature=1.0,
            )
        except Exception:
            return None

        if parsed["connection_found"] and parsed["connection"]:
            event = await self.emit(
                "association",
                parsed["connection"],
                detail=parsed,
                source_ids=[weak["id"]],
                confidence=0.4,
                importance=parsed["novelty"],
            )
            if parsed["worth_storing"]:
                await self.ctx.memory.store(
                    parsed["connection"], kind="semantic", importance=parsed["novelty"],
                    source_event_id=event.id, associate_with=[weak["id"]],
                )
        else:
            await self.emit(
                "no_connection", f"Nothing between this and #{weak['id']}.",
                source_ids=[weak["id"]], importance=0.1,
            )
        return parsed

    async def _find_seed(self) -> str | None:
        """Nothing suspended: pick up an open question, else the most activated memory."""
        row = await self.ctx.db.fetch_one(
            "SELECT content FROM memories WHERE kind = 'question' ORDER BY activation DESC, id DESC LIMIT 1"
        )
        if row is None:
            row = await self.ctx.db.fetch_one(
                "SELECT content FROM memories ORDER BY activation DESC, id DESC LIMIT 1"
            )
        return str(row["content"]) if row else None
