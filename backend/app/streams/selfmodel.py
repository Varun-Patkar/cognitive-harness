"""Self-model stream: what the agent believes about itself, and what it should do next."""

from __future__ import annotations

from typing import Any

from ..events import SELFMODEL
from ..prompts import selfmodel_prompt
from ..schemas import SELF_SCHEMA, as_str, coerce_self
from .base import Stream


class SelfModelStream(Stream):
    name = SELFMODEL

    async def due(self) -> bool:
        """True once enough new activity has accumulated to be worth reflecting on."""
        pending = await self.ctx.db.fetch_value(
            "SELECT COUNT(*) FROM cognitive_events WHERE id > ? AND stream != ?",
            (await self._watermark(), self.name),
            default=0,
        )
        return int(pending) >= self.ctx.config.lifecycle.selfmodel_every_events

    async def _watermark(self) -> int:
        """Last event this stream has already looked at. Persisted, so a restart mid-
        conversation does not make it re-read everything or skip anything."""
        state = await self.ctx.state.get_stream_state(self.name)
        return int((state.suspended_payload or {}).get("last_event_id") or 0)

    async def tick(self) -> dict[str, Any] | None:
        watermark = await self._watermark()
        recent, latest = await self._recent_activity(watermark)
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
        await self.checkpoint(suspended_payload={"last_event_id": latest})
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

    async def _recent_activity(self, since: int) -> tuple[str, int]:
        """Only what it has not already reflected on, newest 25 at most."""
        rows = await self.ctx.db.fetch_all(
            "SELECT id, stream, type, content FROM cognitive_events"
            " WHERE id > ? AND stream != ? ORDER BY id DESC LIMIT 25",
            (since, self.name),
        )
        if not rows:
            return "", since
        latest = max(int(r["id"]) for r in rows)
        lines = [f"[{r['stream']}/{r['type']}] {str(r['content'])[:300]}" for r in reversed(rows)]
        return "\n".join(lines), latest
