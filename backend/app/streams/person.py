"""Person stream: maintains the agent's model of whoever it is talking to.

After a reset this starts genuinely empty. It is the thing that makes talking to the agent
after six months different from talking to it on day one.
"""

from __future__ import annotations

from typing import Any

from ..events import PERSON
from ..prompts import person_prompt
from ..schemas import PERSON_SCHEMA, as_str, coerce_person
from .base import Stream


class PersonStream(Stream):
    name = PERSON

    async def observe(self, user_message: str, reply: str, internal_note: str) -> dict[str, Any] | None:
        current = await self.ctx.state.get_person_model()
        exchange = (
            f"They said:\n{user_message}\n\nYou replied:\n{reply}"
            + (f"\n\nYour private note at the time:\n{internal_note}" if internal_note else "")
        )

        parsed, _raw, meta = await self.call(
            system=person_prompt(current),
            user=exchange,
            schema=PERSON_SCHEMA,
            coerce=lambda raw: (raw if isinstance(raw, dict) else {}),
            desired_output=600,
            temperature=0.6,
        )

        if not parsed.get("changed"):
            await self.emit("no_change", "Nothing new about them.", importance=0.15)
            return None

        updated = coerce_person(parsed, current)
        version = await self.ctx.state.save_person_model(updated, as_str(parsed.get("reason"), "observed"))
        event = await self.emit(
            "person_update",
            as_str(parsed.get("reason"), "Updated model of them."),
            detail={"version": version, "model": updated, "usage": meta},
            confidence=float(updated.get("confidence") or 0.0),
            importance=0.55,
        )
        self.ctx.bus.publish("person_model", {"version": version, "model": updated})
        await self.ctx.memory.store(
            f"About them: {as_str(parsed.get('reason'), 'model updated')}",
            kind="person",
            importance=0.6,
            source_event_id=event.id,
        )
        return {"version": version, "model": updated}
