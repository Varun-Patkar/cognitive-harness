"""Consolidation stream: the dream cycle and the wake cycle.

Runs only while idle. It samples four unrelated things and follows whatever connection
appears, taking no external action. It also handles reorientation after a gap in time.
"""

from __future__ import annotations

from typing import Any

from ..events import CONSOLIDATION
from ..persistence import elapsed_description
from ..prompts import dream_prompt, wake_prompt
from ..schemas import DREAM_SCHEMA, WAKE_SCHEMA, coerce_dream, coerce_wake
from .base import Stream


class ConsolidationStream(Stream):
    name = CONSOLIDATION

    async def dream(self) -> dict[str, Any] | None:
        sample = await self.ctx.memory.sample_for_dream()
        present = {k: v for k, v in sample.items() if v}
        if len(present) < 2:
            await self.emit("idle", "Too little in memory to drift across.", importance=0.05)
            return None

        labels = {
            "recent": "Something recent",
            "unresolved": "Something unresolved",
            "old": "Something old",
            "random": "Something arbitrary",
        }
        body = "\n\n".join(f"{labels[k]}:\n{v['content']}" for k, v in present.items())
        source_ids = [v["id"] for v in present.values()]

        parsed, _raw, meta = await self.call(
            system=dream_prompt(),
            user=body,
            schema=DREAM_SCHEMA,
            coerce=coerce_dream,
            desired_output=550,
            temperature=0.95,
        )
        if not parsed["connection"]:
            await self.emit("empty", "Nothing came of the drift.", importance=0.05)
            return None

        event = await self.emit(
            "dream",
            parsed["connection"],
            detail={**parsed, "usage": meta},
            source_ids=source_ids,
            confidence=parsed["usefulness"],
            importance=parsed["novelty"],
        )

        if parsed["worth_storing"] and parsed["novelty"] >= 0.5 and parsed["usefulness"] >= 0.4:
            await self.ctx.memory.store(
                parsed["connection"], kind="semantic", importance=parsed["novelty"],
                source_event_id=event.id, concepts=parsed["concepts"], links=parsed["links"],
            )
        else:
            await self.ctx.graph.ingest(parsed["concepts"], parsed["links"], source_event_id=event.id)
        if parsed["opens_question"]:
            await self.ctx.memory.store(
                parsed["opens_question"], kind="question", importance=0.6,
                source_event_id=event.id, concepts=parsed["concepts"],
            )
        return {"event_id": event.id, **parsed}

    async def wake(self) -> dict[str, Any] | None:
        """Reorient after a gap. Runs once on boot, before the user says anything."""
        state = await self.ctx.state.get_harness_state()
        elapsed = elapsed_description(state.last_tick_at or state.born_at)

        digest_rows = await self.ctx.db.fetch_all(
            "SELECT stream, content FROM digests ORDER BY id DESC LIMIT 3"
        )
        digests = "\n\n".join(f"[{r['stream']}] {r['content']}" for r in digest_rows)
        question_rows = await self.ctx.db.fetch_all(
            "SELECT content FROM memories WHERE kind = 'question' ORDER BY activation DESC LIMIT 5"
        )
        questions = "\n".join(f"- {r['content']}" for r in question_rows)

        parsed, _raw, meta = await self.call(
            system=wake_prompt(elapsed, digests, questions),
            user="Reorient, then form one waking thought.",
            schema=WAKE_SCHEMA,
            coerce=coerce_wake,
            desired_output=400,
            temperature=0.9,
        )
        if not parsed["waking_thought"]:
            return None

        event = await self.emit(
            "wake",
            parsed["waking_thought"],
            detail={**parsed, "elapsed": elapsed, "usage": meta},
            importance=0.5,
        )
        if parsed["resume_focus"]:
            await self.ctx.state.update_stream(
                "background", suspended_payload={"thought": parsed["resume_focus"], "event_id": event.id}
            )
        if parsed["anything_to_tell_user"] and parsed["message_to_user"]:
            await self.ctx.state.queue_message(parsed["message_to_user"], event.id)
        return {"event_id": event.id, "elapsed": elapsed, **parsed}
