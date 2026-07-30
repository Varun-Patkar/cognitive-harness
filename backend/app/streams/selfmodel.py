"""Self-model stream: what the agent believes about itself, and what it should do next."""

from __future__ import annotations

from typing import Any

from ..events import SELFMODEL
from ..prompts import selfmodel_prompt
from ..schemas import SELF_SCHEMA, as_str, coerce_self
from .base import Stream


class SelfModelStream(Stream):
    name = SELFMODEL

    async def tick(self) -> dict[str, Any] | None:
        recent = await self._recent_activity()
        if not recent.strip():
            return None
        current = await self.ctx.state.get_self_model()

        parsed, _raw, meta = await self.call(
            system=selfmodel_prompt(current, recent),
            user="What, if anything, have you learned about yourself?",
            schema=SELF_SCHEMA,
            coerce=lambda raw: (raw if isinstance(raw, dict) else {}),
            desired_output=550,
            temperature=0.7,
        )

        observation = as_str(parsed.get("observation"))
        next_action = as_str(parsed.get("next_action"), "keep_thinking")
        if not parsed.get("changed"):
            await self.emit("no_change", observation or "Nothing new about myself.", importance=0.15)
            return {"changed": False, "next_action": next_action}

        updated = coerce_self(parsed, current)
        version = await self.ctx.state.save_self_model(updated, observation or "self observation")
        event = await self.emit(
            "self_update",
            observation,
            detail={
                "version": version,
                "inference": as_str(parsed.get("inference")),
                "next_action": next_action,
                "model": updated,
                "usage": meta,
            },
            importance=0.6,
        )
        self.ctx.bus.publish("self_model", {"version": version, "model": updated, "next_action": next_action})
        await self.ctx.memory.store(
            f"About myself: {observation}", kind="self", importance=0.65, source_event_id=event.id
        )
        return {"changed": True, "version": version, "next_action": next_action}

    async def _recent_activity(self) -> str:
        rows = await self.ctx.db.fetch_all(
            "SELECT stream, type, content FROM cognitive_events"
            " WHERE stream != ? ORDER BY id DESC LIMIT 25",
            (self.name,),
        )
        lines = [f"[{r['stream']}/{r['type']}] {str(r['content'])[:300]}" for r in reversed(rows)]
        return "\n".join(lines)
