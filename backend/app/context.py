"""Context window management: the token ledger, compression, and subsession rollover.

Raw history is never deleted. Compression and rollover only change what gets re-injected
into future prompts; every message stays queryable in SQLite forever.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Coroutine

from .config import BudgetConfig, LMStudioConfig
from .db import Database, utcnow
from .events import EventBus

# Average characters per token for pre-flight estimation. Deliberately conservative.
CHARS_PER_TOKEN = 3.4


def estimate_tokens(text: str) -> int:
    return max(1, int(len(text) / CHARS_PER_TOKEN) + 1)


class TokenLedger:
    """Tracks how full a stream's context is.

    The prompt has two parts. `overhead` is the system prompt: regenerated every call,
    roughly constant, and *not* reclaimable — rolling over does not shrink it. `window` is
    the conversation, which compression and rollover can reclaim. Thresholds must be
    measured against the reclaimable part only; measuring against the total makes a large
    system prompt trip rollover on every turn while freeing nothing.

    `window` is derived from the model's reported prompt_tokens, so it is measured rather
    than guessed. `pending` is only the new user text.
    """

    def __init__(self, limit: int, budget: BudgetConfig) -> None:
        self.limit = limit
        self.budget = budget
        self.overhead = 0
        self.window = 0
        self.pending = 0

    @property
    def usable(self) -> int:
        """Context minus the space reserved for the model's own reply."""
        return int(self.limit * (1.0 - self.budget.reply_reserve))

    @property
    def reclaimable(self) -> int:
        """Room the window may occupy once the system prompt has taken its share."""
        return max(1, self.usable - self.overhead)

    @property
    def used(self) -> int:
        return self.overhead + self.window

    @property
    def projected(self) -> int:
        return self.used + self.pending

    @property
    def fraction(self) -> float:
        return (self.window + self.pending) / self.reclaimable

    @property
    def starved(self) -> bool:
        """The system prompt alone leaves almost no room; rollover cannot fix this."""
        return self.reclaimable < self.limit * 0.2

    @property
    def should_compress(self) -> bool:
        return self.fraction >= self.budget.compress_at

    @property
    def should_rollover(self) -> bool:
        return self.fraction >= self.budget.rollover_at

    @property
    def must_refuse(self) -> bool:
        return self.fraction >= self.budget.refuse_at

    def set_overhead(self, system_text: str) -> None:
        self.overhead = estimate_tokens(system_text)

    def add_pending(self, text: str) -> None:
        self.pending += estimate_tokens(text)

    def settle(self, prompt_tokens: int, appended_text: str = "") -> None:
        total = prompt_tokens if prompt_tokens > 0 else self.projected
        reply = estimate_tokens(appended_text) if appended_text.strip() else 0
        self.window = max(0, total - self.overhead) + reply
        self.pending = 0

    def reset(self, window_tokens: int = 0) -> None:
        self.window = window_tokens
        self.pending = 0

    def reply_budget(self, lm: LMStudioConfig, desired_output: int) -> int:
        """Room left for the reply, including whatever the model spends on reasoning."""
        headroom = self.limit - self.projected - 64
        return max(256, min(lm.reasoning_token_reserve + desired_output, headroom))

    def snapshot(self) -> dict[str, Any]:
        return {
            "limit": self.limit,
            "usable": self.usable,
            "overhead": self.overhead,
            "reclaimable": self.reclaimable,
            "window": self.window,
            "used": self.used,
            "pending": self.pending,
            "fraction": round(self.fraction, 4),
            "compress_at": self.budget.compress_at,
            "rollover_at": self.budget.rollover_at,
            "starved": self.starved,
        }


DigestFn = Callable[[list[dict[str, Any]]], Coroutine[Any, Any, dict[str, Any]]]


class ContextWindow:
    """One stream's live prompt window, backed by the messages table."""

    def __init__(
        self,
        db: Database,
        bus: EventBus,
        stream: str,
        ledger: TokenLedger,
    ) -> None:
        self.db = db
        self.bus = bus
        self.stream = stream
        self.ledger = ledger
        self.subsession_id: int | None = None

    async def ensure_subsession(self) -> int:
        if self.subsession_id is not None:
            return self.subsession_id
        row = await self.db.fetch_one(
            "SELECT id FROM subsessions WHERE stream = ? AND closed_at IS NULL ORDER BY seq DESC LIMIT 1",
            (self.stream,),
        )
        if row is not None:
            self.subsession_id = int(row["id"])
        else:
            self.subsession_id = await self._open_subsession(None)
        return self.subsession_id

    async def _open_subsession(self, seed_digest_id: int | None) -> int:
        seq = int(
            await self.db.fetch_value(
                "SELECT MAX(seq) FROM subsessions WHERE stream = ?", (self.stream,), default=0
            )
        ) + 1
        return await self.db.execute(
            "INSERT INTO subsessions (stream, seq, opened_at, seed_digest_id) VALUES (?, ?, ?, ?)",
            (self.stream, seq, utcnow(), seed_digest_id),
        )

    async def append(self, role: str, content: str, tokens: int = 0, reasoning: str | None = None) -> int:
        subsession_id = await self.ensure_subsession()
        message_id = await self.db.execute(
            """
            INSERT INTO messages (subsession_id, stream, role, content, reasoning, tokens, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (subsession_id, self.stream, role, content, reasoning, tokens, utcnow()),
        )
        return message_id

    async def active_messages(self) -> list[dict[str, Any]]:
        subsession_id = await self.ensure_subsession()
        rows = await self.db.fetch_all(
            "SELECT id, role, content FROM messages"
            " WHERE subsession_id = ? AND active = 1 ORDER BY id ASC",
            (subsession_id,),
        )
        return [{"id": int(r["id"]), "role": r["role"], "content": r["content"]} for r in rows]

    async def history(self, limit: int = 200) -> list[dict[str, Any]]:
        """Full stream history across all subsessions, for the observer only."""
        rows = await self.db.fetch_all(
            "SELECT id, subsession_id, role, content, reasoning, tokens, active, created_at"
            " FROM messages WHERE stream = ? ORDER BY id DESC LIMIT ?",
            (self.stream, limit),
        )
        return [dict(r) for r in reversed(rows)]

    # --- compression ----------------------------------------------------------

    async def compress(self, make_digest: DigestFn) -> dict[str, Any] | None:
        """Fold the oldest half of the window into a digest and deactivate those rows."""
        messages = await self.active_messages()
        if len(messages) < 6:
            return None
        cutoff = len(messages) // 2
        older, kept = messages[:cutoff], messages[cutoff:]
        digest = await make_digest(older)
        digest_text = json.dumps(digest, ensure_ascii=False)

        subsession_id = await self.ensure_subsession()
        digest_id = await self.db.execute(
            """
            INSERT INTO digests (stream, subsession_id, content, covers_from, covers_to, tokens, kind, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'compression', ?)
            """,
            (
                self.stream,
                subsession_id,
                digest_text,
                older[0]["id"],
                older[-1]["id"],
                estimate_tokens(digest_text),
                utcnow(),
            ),
        )
        await self.db.execute_many(
            [("UPDATE messages SET active = 0 WHERE id = ?", (m["id"],)) for m in older]
        )
        await self.append("system", _digest_prompt(digest), tokens=estimate_tokens(digest_text))
        self.ledger.reset(estimate_tokens(digest_text) + sum(estimate_tokens(m["content"]) for m in kept))

        payload = {"stream": self.stream, "digest_id": digest_id, "compressed": len(older), "digest": digest}
        self.bus.publish("compression", payload)
        return payload

    async def rollover(self, make_digest: DigestFn, seed_blocks: list[str]) -> dict[str, Any]:
        """Close this subsession and open a fresh one seeded only by a digest."""
        messages = await self.active_messages()
        digest = await make_digest(messages) if messages else {"summary": "", "facts": []}
        digest_text = json.dumps(digest, ensure_ascii=False)
        old_id = await self.ensure_subsession()

        digest_id = await self.db.execute(
            """
            INSERT INTO digests (stream, subsession_id, content, covers_from, covers_to, tokens, kind, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'rollover', ?)
            """,
            (
                self.stream,
                old_id,
                digest_text,
                messages[0]["id"] if messages else 0,
                messages[-1]["id"] if messages else 0,
                estimate_tokens(digest_text),
                utcnow(),
            ),
        )
        await self.db.execute(
            "UPDATE subsessions SET closed_at = ?, close_reason = 'rollover' WHERE id = ?",
            (utcnow(), old_id),
        )

        self.subsession_id = await self._open_subsession(digest_id)
        self.ledger.reset(0)
        for block in [_digest_prompt(digest), *seed_blocks]:
            if block.strip():
                await self.append("system", block)

        payload = {
            "stream": self.stream,
            "digest_id": digest_id,
            "closed_subsession": old_id,
            "new_subsession": self.subsession_id,
            "digest": digest,
        }
        self.bus.publish("rollover", payload)
        return payload


def _digest_prompt(digest: dict[str, Any]) -> str:
    """Render a digest as the compact state block that seeds continued thinking."""
    lines = ["[carried forward from earlier thinking]"]
    if digest.get("summary"):
        lines.append(f"Summary: {digest['summary']}")
    for label, key in (
        ("Established", "facts"),
        ("Still open", "open_questions"),
        ("Decided", "decisions"),
        ("Ruled out", "discarded"),
    ):
        values = digest.get(key) or []
        if values:
            lines.append(f"{label}:")
            lines.extend(f"  - {v}" for v in values)
    return "\n".join(lines)
