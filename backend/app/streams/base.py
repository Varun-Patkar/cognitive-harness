"""Base class shared by every cognitive stream."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Callable, Sequence

from ..context import ContextWindow, TokenLedger, estimate_tokens
from ..events import CognitiveEvent
from ..prompts import digest_prompt
from ..schemas import DIGEST_SCHEMA, coerce_digest

if TYPE_CHECKING:  # avoids a circular import at runtime
    from ..cognition import Cognition


class BudgetExhausted(RuntimeError):
    """Raised instead of silently truncating a prompt that will not fit."""


def meta_preview(result: Any) -> dict[str, Any]:
    return {
        "prompt_tokens": getattr(result, "prompt_tokens", 0),
        "completion_tokens": getattr(result, "completion_tokens", 0),
        "finish_reason": getattr(result, "finish_reason", None),
    }


class Stream:
    name: str = "stream"

    def __init__(self, ctx: "Cognition") -> None:
        self.ctx = ctx
        self.ledger = TokenLedger(ctx.config.lmstudio.context_length, ctx.config.budget)
        self.window = ContextWindow(ctx.db, ctx.bus, self.name, self.ledger)

    # --- lifecycle ------------------------------------------------------------

    async def hydrate(self) -> None:
        """Restore position from SQLite. Called once at boot, never mid-run."""
        state = await self.ctx.state.get_stream_state(self.name)
        self.window.subsession_id = state.subsession_id
        await self.window.ensure_subsession()
        self.ledger.reset(state.tokens_used)
        await self.ctx.state.update_stream(self.name, subsession_id=self.window.subsession_id)

    async def checkpoint(self, **fields: Any) -> None:
        await self.ctx.state.update_stream(
            self.name,
            subsession_id=self.window.subsession_id,
            tokens_used=self.ledger.window,
            **fields,
        )

    def rebase(self, context_length: int) -> None:
        """A model swap changes the ceiling, so every ledger is re-baselined."""
        self.ledger.limit = context_length

    # --- the single place any stream talks to the model -----------------------

    async def call(
        self,
        *,
        system: str,
        user: str,
        schema: dict[str, Any] | None,
        coerce: Callable[[Any], Any] | None = None,
        desired_output: int = 400,
        temperature: float = 0.8,
        seed_blocks: Sequence[str] = (),
    ) -> tuple[Any, str, dict[str, Any]]:
        """Run one turn. Returns (parsed, raw_content, call_metadata)."""
        model = self.ctx.chat_model
        if not model:
            raise BudgetExhausted("no chat model selected")

        await self.window.ensure_subsession()

        # Budget is checked before anything is written, so a rollover never strands the
        # message that triggered it in the closed subsession. Only the new user text is
        # pending: the system prompt is accounted for separately as fixed overhead.
        self.ledger.set_overhead(system)
        self.ledger.pending = estimate_tokens(user)

        if self.ledger.starved:
            await self.emit(
                "context_pressure",
                "The standing prompt leaves almost no room to think in this context size.",
                detail=self.ledger.snapshot(),
                importance=0.7,
            )

        if self.ledger.should_rollover:
            await self.window.rollover(self._make_digest, list(seed_blocks))
            self.ledger.pending = estimate_tokens(user)
            if self.ledger.should_rollover:
                # A fresh window is already over the line, so rolling again would reclaim
                # nothing. Report the pressure and proceed rather than thrashing.
                await self.emit(
                    "context_pressure",
                    "A fresh window is still over the rollover threshold.",
                    detail=self.ledger.snapshot(),
                    importance=0.7,
                )
        elif self.ledger.should_compress:
            await self.window.compress(self._make_digest)
            self.ledger.pending = estimate_tokens(user)

        if self.ledger.must_refuse and not self.ledger.starved:
            raise BudgetExhausted(f"{self.name}: prompt does not fit even after rollover")

        await self.window.append("user", user)
        history = await self.window.active_messages()
        # Carried-forward digests are stored as system rows but may sit anywhere in the
        # window. Chat templates require a single leading system message, so hoist them.
        carried = [m["content"] for m in history if m["role"] == "system"]
        turns = [{"role": m["role"], "content": m["content"]} for m in history if m["role"] != "system"]
        system_content = "\n\n".join([system, *carried])
        payload = [{"role": "system", "content": system_content}, *turns]

        result = await self.ctx.client.chat(
            model=model,
            messages=payload,
            max_tokens=self.ledger.reply_budget(self.ctx.config.lmstudio, desired_output),
            temperature=temperature,
            json_schema=schema,
            schema_name=self.name,
        )
        await self.ctx.state.record_usage(
            self.name, result.model, result.prompt_tokens, result.completion_tokens, result.latency_ms
        )
        self.ledger.settle(result.prompt_tokens, result.content)
        await self.window.append(
            "assistant", result.content, tokens=result.completion_tokens, reasoning=result.reasoning
        )
        await self.checkpoint()

        parsed: Any = result.content
        if schema is not None:
            try:
                parsed = result.parse_json()
            except (json.JSONDecodeError, ValueError):
                parsed = None
                # Never fail silently: a malformed reply must be visible, not an empty tick.
                self.ctx.bus.publish(
                    "parse_failure",
                    {"stream": self.name, "raw": result.content[:2000],
                     "finish_reason": result.finish_reason},
                )
                await self.emit(
                    "parse_failure",
                    "Spent the whole budget reasoning and produced nothing."
                    if not result.content.strip()
                    else f"Output did not parse as JSON (finish={result.finish_reason}).",
                    detail={
                        "raw": result.content[:4000],
                        "reasoning_tail": (result.reasoning or "")[-800:],
                        "usage": meta_preview(result),
                    },
                    importance=0.2,
                )
        if coerce is not None:
            parsed = coerce(parsed)

        if result.finish_reason == "length":
            # Salvaged or not, hitting the cap is worth seeing in the mirror.
            self.ctx.bus.publish(
                "truncated",
                {"stream": self.name, "recovered": parsed is not None,
                 "completion_tokens": result.completion_tokens},
            )

        meta = {
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "latency_ms": result.latency_ms,
            "finish_reason": result.finish_reason,
            "reasoning": result.reasoning,
            "ledger": self.ledger.snapshot(),
        }
        self.ctx.bus.publish("stream_call", {"stream": self.name, **meta})
        return parsed, result.content, meta

    # --- helpers --------------------------------------------------------------

    async def probe(
        self,
        *,
        system: str,
        user: str,
        schema: dict[str, Any] | None,
        coerce: Callable[[Any], Any] | None = None,
        desired_output: int = 300,
        temperature: float = 1.0,
    ) -> Any | None:
        """A one-shot question that never enters the window.

        Cheap side-checks (is there a link between these two things?) used to be routed
        through `call`, which meant every throwaway probe permanently consumed context in
        the stream that asked it. Probes are stateless by definition, so they are billed
        to the hourly governor and then forgotten. Returns None if anything goes wrong.
        """
        model = self.ctx.chat_model
        if not model:
            return None
        try:
            result = await self.ctx.client.chat(
                model=model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                max_tokens=self.ctx.config.lmstudio.reasoning_token_reserve + desired_output,
                temperature=temperature,
                json_schema=schema,
                schema_name=f"{self.name}_probe",
            )
        except Exception:
            return None
        await self.ctx.state.record_usage(
            f"{self.name}:probe", result.model, result.prompt_tokens,
            result.completion_tokens, result.latency_ms,
        )
        parsed: Any = result.content
        if schema is not None:
            try:
                parsed = result.parse_json()
            except (json.JSONDecodeError, ValueError):
                parsed = None
        return coerce(parsed) if coerce is not None else parsed

    async def _make_digest(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        """Compress a span of this stream's own output. Bypasses `call` deliberately:
        compression must never itself trigger compression."""
        model = self.ctx.chat_model
        transcript = "\n\n".join(f"[{m['role']}] {m['content']}" for m in messages)[:24000]
        if not model or not transcript.strip():
            return coerce_digest({"summary": transcript[:2000]})
        try:
            result = await self.ctx.client.chat(
                model=model,
                messages=[
                    {"role": "system", "content": digest_prompt()},
                    {"role": "user", "content": transcript},
                ],
                max_tokens=self.ctx.config.lmstudio.reasoning_token_reserve + 700,
                temperature=0.3,
                json_schema=DIGEST_SCHEMA,
                schema_name="digest",
            )
            await self.ctx.state.record_usage(
                f"{self.name}:digest", result.model, result.prompt_tokens,
                result.completion_tokens, result.latency_ms,
            )
            return coerce_digest(result.parse_json())
        except Exception:
            # A failed digest must not lose the span; fall back to raw truncation.
            return coerce_digest({"summary": transcript[:2000]})

    async def emit(
        self,
        type_: str,
        content: str,
        *,
        detail: dict[str, Any] | None = None,
        parent_id: int | None = None,
        source_ids: Sequence[int] = (),
        confidence: float = 0.5,
        importance: float = 0.5,
    ) -> CognitiveEvent:
        return await self.ctx.log.append(
            CognitiveEvent(
                stream=self.name,
                type=type_,
                content=content,
                detail=detail,
                parent_id=parent_id,
                source_ids=[int(s) for s in source_ids],
                confidence=confidence,
                importance=importance,
                subsession_id=self.window.subsession_id,
            )
        )

    async def last_event(self, types: Sequence[str] = ()) -> dict[str, Any] | None:
        if types:
            placeholders = ",".join("?" for _ in types)
            row = await self.ctx.db.fetch_one(
                f"SELECT * FROM cognitive_events WHERE stream = ? AND type IN ({placeholders})"
                " ORDER BY id DESC LIMIT 1",
                (self.name, *types),
            )
        else:
            row = await self.ctx.db.fetch_one(
                "SELECT * FROM cognitive_events WHERE stream = ? ORDER BY id DESC LIMIT 1",
                (self.name,),
            )
        return dict(row) if row else None
