"""The cognitive container: wires services and streams together and exposes the
high-level operations the scheduler and API call into."""

from __future__ import annotations

import asyncio
from typing import Any

from .config import Config
from .context import estimate_tokens
from .db import Database, parse_ts, utcnow
from .events import ALL_STREAMS, EventBus, EventLog, log_system_event
from .graph import ConceptGraph
from .lmstudio import LMStudioClient, ModelInfo
from .memory import MemoryStore
from .persistence import ACTIVE, DORMANT, IDLE_THINKING, StateStore
from .streams import (
    BackgroundStream,
    BudgetExhausted,
    ConsolidationStream,
    ForegroundStream,
    PersonStream,
    SelfModelStream,
)
from .tools.scratchpad import Scratchpad


class Cognition:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.db = Database(config.db_file)
        self.bus = EventBus()
        self.log = EventLog(self.db, self.bus)
        self.state = StateStore(self.db)
        self.client = LMStudioClient(config.lmstudio)
        self.graph = ConceptGraph(self.db, config.memory)
        self.memory = MemoryStore(self.db, self.client, config.memory, self.graph)
        self.scratchpad = Scratchpad(self.db, config.scratchpad)

        self.chat_model: str | None = None
        self.embed_model: str | None = None
        self.models: list[ModelInfo] = []
        self.recovered_from_crash = False

        # LM Studio serialises inference anyway; this makes that explicit and bounded.
        self.inference_lock = asyncio.Semaphore(max(1, config.lifecycle.max_inflight))
        self._tasks: set[asyncio.Task[Any]] = set()

        self.foreground = ForegroundStream(self)
        self.person = PersonStream(self)
        self.background = BackgroundStream(self)
        self.selfmodel = SelfModelStream(self)
        self.consolidation = ConsolidationStream(self)
        self.streams = {
            s.name: s
            for s in (self.foreground, self.person, self.background, self.selfmodel, self.consolidation)
        }

    # --- boot / shutdown ------------------------------------------------------

    async def boot(self) -> dict[str, Any]:
        await self.db.connect()
        state = await self.state.ensure_initialised(self.config.lmstudio.context_length)
        crashed = state.crashed_last_run
        self.recovered_from_crash = crashed

        await self._discover_models(state.chat_model, state.embed_model)
        for stream in self.streams.values():
            await stream.hydrate()

        await self.state.clear_shutdown()
        await log_system_event(
            self.log,
            "boot",
            "Harness started.",
            {
                "generation": state.generation,
                "recovered_from_crash": crashed,
                "chat_model": self.chat_model,
                "embed_model": self.embed_model,
            },
        )
        return {"generation": state.generation, "recovered_from_crash": crashed}

    async def shutdown(self) -> None:
        # Detached cognition must finish before the database closes under it.
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
        for stream in self.streams.values():
            await stream.checkpoint()
        await self.state.mark_shutdown()
        await log_system_event(self.log, "shutdown", "Harness stopped cleanly.")
        await self.client.aclose()
        await self.db.close()

    async def _discover_models(self, saved_chat: str | None, saved_embed: str | None) -> None:
        try:
            self.models = await self.client.list_models()
        except Exception:
            self.models = []
        llms = [m.key for m in self.models if m.kind == "llm"]
        embeds = [m.key for m in self.models if m.kind == "embedding"]
        lm = self.config.lmstudio

        self.chat_model = _first_available([saved_chat, lm.preferred_chat_model], llms)
        self.embed_model = _first_available([saved_embed, lm.preferred_embed_model], embeds)
        self.memory.set_embed_model(self.embed_model)
        await self.state.update_harness(chat_model=self.chat_model, embed_model=self.embed_model)

    async def select_model(self, chat_model: str | None, embed_model: str | None, context_length: int | None) -> dict[str, Any]:
        """Swapping the model re-baselines every ledger, since the ceiling may change."""
        if chat_model:
            self.chat_model = chat_model
        if embed_model:
            self.embed_model = embed_model
            self.memory.set_embed_model(embed_model)
        if context_length:
            self.config.lmstudio.context_length = int(context_length)
            for stream in self.streams.values():
                stream.rebase(int(context_length))
        await self.state.update_harness(
            chat_model=self.chat_model,
            embed_model=self.embed_model,
            context_length=self.config.lmstudio.context_length,
        )
        await log_system_event(
            self.log,
            "model_change",
            f"Model set to {self.chat_model}.",
            {"chat_model": self.chat_model, "embed_model": self.embed_model,
             "context_length": self.config.lmstudio.context_length},
        )
        return await self.status()

    # --- conversation ---------------------------------------------------------

    async def handle_user_message(self, message: str) -> dict[str, Any]:
        async with self.inference_lock:
            await self.state.update_harness(lifecycle_mode=ACTIVE)
            result = await self.foreground.respond(message)
            await self.state.mark_user_activity()
            await self.state.update_stream("background", backoff_step=0)

        # Modelling the person happens after they have been answered, not before.
        task = asyncio.create_task(self._observe_person(message, result))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return result

    async def _observe_person(self, message: str, result: dict[str, Any]) -> None:
        try:
            async with self.inference_lock:
                await self.person.observe(message, result["reply"], result.get("internal_note", ""))
        except Exception as exc:
            await log_system_event(self.log, "error", f"person stream failed: {exc}")

    async def collect_pending_messages(self) -> list[dict[str, Any]]:
        """Thoughts the agent queued while the user was away, surfaced on their return."""
        pending = await self.state.undelivered_messages()
        if pending:
            await self.state.mark_delivered([int(p["id"]) for p in pending])
        return pending

    # --- idle cognition -------------------------------------------------------

    async def run_idle_cycle(self, mode: str) -> dict[str, Any]:
        """One pass of background thinking. Returns what actually ran."""
        ran: dict[str, Any] = {}
        if not await self._within_budget():
            return {"skipped": "token budget exhausted for this hour"}

        paused = set((await self.state.get_harness_state()).paused_streams)

        async with self.inference_lock:
            await self.memory.decay()
            if "background" not in paused:
                ran["background"] = await self._safely(self.background.tick)
            # The self-model runs on evidence, not on idleness: gating it on
            # IDLE_THINKING meant a long conversation never produced a single revision.
            if "selfmodel" not in paused and await self.selfmodel.due():
                ran["selfmodel"] = await self._safely(self.selfmodel.tick)
            if mode == IDLE_THINKING and "consolidation" not in paused:
                ran["consolidation"] = await self._safely(self.consolidation.dream)
        await self.state.update_harness(last_tick_at=utcnow())
        return ran

    async def run_wake_cycle(self) -> dict[str, Any] | None:
        async with self.inference_lock:
            return await self._safely(self.consolidation.wake)

    async def _safely(self, fn: Any) -> Any:
        try:
            return await fn()
        except BudgetExhausted as exc:
            await log_system_event(self.log, "budget_refused", str(exc))
            return {"error": str(exc)}
        except Exception as exc:
            await log_system_event(self.log, "error", f"{fn.__qualname__} failed: {exc}")
            return {"error": str(exc)}

    async def _within_budget(self) -> bool:
        used = await self.state.hourly_tokens()
        return used < self.config.budget.max_tokens_per_hour

    # --- observation ----------------------------------------------------------

    async def status(self) -> dict[str, Any]:
        state = await self.state.get_harness_state()
        stream_states = {}
        for name in ALL_STREAMS:
            persisted = await self.state.get_stream_state(name)
            stream = self.streams[name]
            stream_states[name] = {
                **persisted.to_dict(),
                "ledger": stream.ledger.snapshot(),
            }
        return {
            "harness": {**state.to_dict(), "recovered_from_crash": self.recovered_from_crash},
            "streams": stream_states,
            "models": {
                "chat": self.chat_model,
                "embed": self.embed_model,
                "available": [m.to_dict() for m in self.models],
                "context_length": self.config.lmstudio.context_length,
            },
            "memory": await self.memory.stats(),
            "tokens_this_hour": await self.state.hourly_tokens(),
            "token_ceiling_per_hour": self.config.budget.max_tokens_per_hour,
            "observers": self.bus.subscriber_count,
        }

    async def refresh_models(self) -> list[dict[str, Any]]:
        try:
            self.models = await self.client.list_models()
        except Exception:
            pass
        return [m.to_dict() for m in self.models]


def _first_available(preferences: list[str | None], available: list[str]) -> str | None:
    for candidate in preferences:
        if candidate and candidate in available:
            return candidate
    return available[0] if available else None


__all__ = ["Cognition", "estimate_tokens", "parse_ts", "ACTIVE", "IDLE_THINKING", "DORMANT"]
