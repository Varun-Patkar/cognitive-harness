"""Background stream: keeps thinking when nothing is being asked.

This is where the serendipity mechanism lives. Two *named* concepts that have never been
connected are put side by side and cheaply tested for a real relation. Almost always
there isn't one, and that cheap "no" is what makes the occasional "yes" worth having.
"""

from __future__ import annotations

import random
from typing import Any

from ..events import BACKGROUND
from ..graph import format_graph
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
        collision = await self._test_collision()

        surfaced = format_memories(memories)
        if collision and collision["connection_found"]:
            surfaced += f"\n\n[a connection you already noticed] {collision['connection']}"

        concept_ids = await self.ctx.graph.concepts_for_memories([m["id"] for m in memories])
        graph_view = format_graph(await self.ctx.graph.neighbourhood(concept_ids))

        self_model = await self.ctx.state.get_self_model()
        parsed, _raw, meta = await self.call(
            system=background_prompt(self_model, surfaced, suspended, graph_view),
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
                concepts=parsed["concepts"],
                links=parsed["links"],
            )
        else:
            # The thought was not worth keeping, but the concepts it named still are.
            await self.ctx.graph.ingest(parsed["concepts"], parsed["links"], source_event_id=event.id)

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

    async def _test_collision(self) -> dict[str, Any] | None:
        """Take two active but unconnected concepts and ask whether they actually relate.

        Runs as a probe, not a `call`: the honest answer is usually "nothing", and a
        throwaway "nothing" must not cost this stream a permanent slice of its window.
        """
        pair = await self.ctx.graph.pick_collision()
        if pair is None:
            return None
        first, second = pair

        parsed = await self.probe(
            system=weak_link_prompt(first["label"], second["label"]),
            user=f"Is there a real relation between \"{first['label']}\" and \"{second['label']}\"?",
            schema=WEAK_LINK_SCHEMA,
            coerce=coerce_weak_link,
            desired_output=300,
        )
        if parsed is None:
            return None

        if parsed["connection_found"] and parsed["connection"]:
            event = await self.emit(
                "association",
                parsed["connection"],
                detail={**parsed, "between": [first["label"], second["label"]]},
                confidence=0.4,
                importance=parsed["novelty"],
            )
            await self.ctx.graph.link(
                first["label"], second["label"], parsed["relation"], source_event_id=event.id
            )
            if parsed["worth_storing"]:
                await self.ctx.memory.store(
                    parsed["connection"], kind="semantic", importance=parsed["novelty"],
                    source_event_id=event.id, concepts=[first["label"], second["label"]],
                )
        else:
            await self.emit(
                "no_connection",
                f"Nothing between \"{first['label']}\" and \"{second['label']}\".",
                importance=0.1,
            )
        return parsed

    async def _find_seed(self) -> str | None:
        """Pick something to think about that is not the thing just thought about.

        Taking the single most-activated memory locked the stream in a loop: retrieval
        re-activates whatever it returns, so the argmax stayed the argmax and the stream
        spent its life re-reading its own last output. Sampling from the top of the pool,
        with this stream's own recent output excluded, breaks both halves of that.
        """
        recent = await self.ctx.db.fetch_all(
            "SELECT id FROM cognitive_events WHERE stream = ? ORDER BY id DESC LIMIT 4", (self.name,)
        )
        exclude = [int(r["id"]) for r in recent]
        placeholders = ",".join("?" for _ in exclude) or "NULL"
        pool_size = max(1, self.ctx.config.memory.seed_pool)

        for kind_filter in ("kind = 'question'", "1 = 1"):
            rows = await self.ctx.db.fetch_all(
                f"SELECT content FROM memories WHERE {kind_filter}"
                f" AND (source_event_id IS NULL OR source_event_id NOT IN ({placeholders}))"
                " ORDER BY activation DESC, id DESC LIMIT ?",
                (*exclude, pool_size),
            )
            if rows:
                return str(random.choice(rows)["content"])
        return None
