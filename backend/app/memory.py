"""Associative memory.

Retrieval deliberately sacrifices precision: alongside the most relevant memories it
returns one weakly-related item and one recently-active item. That imprecision is the
mechanism that lets unrelated concepts collide and produce a genuine association.
"""

from __future__ import annotations

import random
from typing import Any, Sequence

import numpy as np

from .config import MemoryConfig
from .db import Database, utcnow
from .lmstudio import LMStudioClient


def _to_blob(vector: Sequence[float]) -> bytes:
    return np.asarray(vector, dtype=np.float32).tobytes()


def _from_blob(blob: bytes | None) -> np.ndarray | None:
    if not blob:
        return None
    return np.frombuffer(blob, dtype=np.float32)


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    if a.size == 0 or b.size != a.size:
        return 0.0
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(np.dot(a, b) / denom) if denom else 0.0


class MemoryStore:
    def __init__(self, db: Database, client: LMStudioClient, cfg: MemoryConfig) -> None:
        self.db = db
        self.client = client
        self.cfg = cfg
        self.embed_model: str | None = None

    def set_embed_model(self, model: str | None) -> None:
        self.embed_model = model

    async def _embed(self, text: str) -> bytes | None:
        if not self.embed_model or not text.strip():
            return None
        try:
            vectors = await self.client.embed(self.embed_model, [text])
        except Exception:
            return None
        return _to_blob(vectors[0]) if vectors else None

    # --- writing --------------------------------------------------------------

    async def store(
        self,
        content: str,
        *,
        kind: str = "episodic",
        importance: float = 0.5,
        source_event_id: int | None = None,
        associate_with: Sequence[int] = (),
    ) -> int | None:
        content = content.strip()
        if not content:
            return None
        embedding = await self._embed(content)
        now = utcnow()
        memory_id = await self.db.execute(
            """
            INSERT INTO memories (content, kind, embedding, activation, importance,
                                  times_activated, last_activated_at, source_event_id, created_at)
            VALUES (?, ?, ?, 1.0, ?, 0, ?, ?, ?)
            """,
            (content, kind, embedding, importance, now, source_event_id, now),
        )
        for other in associate_with:
            await self.associate(memory_id, int(other), 0.6)
        return memory_id

    async def associate(self, from_id: int, to_id: int, weight: float = 0.5) -> None:
        if from_id == to_id:
            return
        now = utcnow()
        for a, b in ((from_id, to_id), (to_id, from_id)):
            await self.db.execute(
                "INSERT INTO associations (from_id, to_id, weight, created_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(from_id, to_id) DO UPDATE SET weight = MIN(1.0, weight + 0.1)",
                (a, b, weight, now),
            )

    # --- activation dynamics --------------------------------------------------

    async def decay(self) -> None:
        await self.db.execute(
            "UPDATE memories SET activation = MAX(0.0, activation - ?)", (self.cfg.decay_per_tick,)
        )

    async def activate(self, memory_ids: Sequence[int], amount: float = 0.5) -> None:
        """Bump activation and let it spread outward along association edges."""
        if not memory_ids:
            return
        now = utcnow()
        frontier = [(int(m), amount) for m in memory_ids]
        touched: set[int] = set()

        for _ in range(self.cfg.spread_depth):
            if not frontier:
                break
            next_frontier: list[tuple[int, float]] = []
            for memory_id, strength in frontier:
                if memory_id in touched or strength < 0.05:
                    continue
                touched.add(memory_id)
                await self.db.execute(
                    "UPDATE memories SET activation = MIN(1.0, activation + ?),"
                    " times_activated = times_activated + 1, last_activated_at = ? WHERE id = ?",
                    (strength, now, memory_id),
                )
                neighbours = await self.db.fetch_all(
                    "SELECT to_id, weight FROM associations WHERE from_id = ?", (memory_id,)
                )
                for row in neighbours:
                    next_frontier.append(
                        (int(row["to_id"]), strength * self.cfg.spread_factor * float(row["weight"]))
                    )
            frontier = next_frontier

    # --- retrieval ------------------------------------------------------------

    async def _all_with_vectors(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            "SELECT id, content, kind, embedding, activation, importance, last_activated_at FROM memories"
        )
        return [
            {
                "id": int(r["id"]),
                "content": r["content"],
                "kind": r["kind"],
                "vector": _from_blob(r["embedding"]),
                "activation": float(r["activation"]),
                "importance": float(r["importance"]),
                "last_activated_at": r["last_activated_at"],
            }
            for r in rows
        ]

    async def retrieve(self, query: str, *, include_serendipity: bool = True) -> list[dict[str, Any]]:
        """Return relevant memories plus, optionally, the deliberate weak and random links."""
        candidates = await self._all_with_vectors()
        if not candidates:
            return []

        query_vector = _from_blob(await self._embed(query))
        scored: list[tuple[float, dict[str, Any]]] = []
        for candidate in candidates:
            if query_vector is not None and candidate["vector"] is not None:
                score = _cosine(query_vector, candidate["vector"])
            else:
                score = _lexical_overlap(query, candidate["content"])
            scored.append((score, candidate))
        scored.sort(key=lambda pair: pair[0], reverse=True)

        picked: list[dict[str, Any]] = []
        used: set[int] = set()

        def take(entry: dict[str, Any], relation: str, score: float) -> None:
            if entry["id"] in used:
                return
            used.add(entry["id"])
            picked.append({**{k: v for k, v in entry.items() if k != "vector"},
                           "relation": relation, "similarity": round(score, 4)})

        for score, entry in scored[: self.cfg.retrieve_relevant]:
            take(entry, "relevant", score)

        if include_serendipity:
            lo, hi = self.cfg.weak_similarity_band
            weak_pool = [(s, e) for s, e in scored if lo <= s <= hi and e["id"] not in used]
            for score, entry in random.sample(weak_pool, min(self.cfg.retrieve_weak, len(weak_pool))):
                take(entry, "weak", score)

            recent_pool = sorted(
                (e for e in candidates if e["id"] not in used),
                key=lambda e: (e["activation"], e["last_activated_at"] or ""),
                reverse=True,
            )[:12]
            for entry in random.sample(recent_pool, min(self.cfg.retrieve_random, len(recent_pool))):
                take(entry, "random", 0.0)

        await self.activate([p["id"] for p in picked], amount=0.25)
        return picked[: self.cfg.max_memories_returned]

    async def sample_for_dream(self) -> dict[str, Any]:
        """One recent experience, one unresolved question, one old memory, one random."""
        async def one(sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
            row = await self.db.fetch_one(sql, params)
            return {"id": int(row["id"]), "content": row["content"], "kind": row["kind"]} if row else None

        return {
            "recent": await one("SELECT * FROM memories ORDER BY id DESC LIMIT 1"),
            "unresolved": await one(
                "SELECT * FROM memories WHERE kind = 'question' ORDER BY RANDOM() LIMIT 1"
            ),
            "old": await one("SELECT * FROM memories ORDER BY id ASC LIMIT 1"),
            "random": await one("SELECT * FROM memories ORDER BY RANDOM() LIMIT 1"),
        }

    async def stats(self) -> dict[str, Any]:
        total = int(await self.db.fetch_value("SELECT COUNT(*) FROM memories", default=0))
        links = int(await self.db.fetch_value("SELECT COUNT(*) FROM associations", default=0))
        mean = float(await self.db.fetch_value("SELECT AVG(activation) FROM memories", default=0.0) or 0.0)
        return {"memories": total, "associations": links, "mean_activation": round(mean, 3)}

    async def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            "SELECT id, content, kind, activation, importance, times_activated, created_at"
            " FROM memories ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in rows]


def _lexical_overlap(a: str, b: str) -> float:
    """Fallback similarity when no embedding model is loaded."""
    tokens_a = {w for w in a.lower().split() if len(w) > 3}
    tokens_b = {w for w in b.lower().split() if len(w) > 3}
    if not tokens_a or not tokens_b:
        return 0.0
    return len(tokens_a & tokens_b) / len(tokens_a | tokens_b)


def format_memories(memories: Sequence[dict[str, Any]]) -> str:
    """Render retrieved memories for a prompt. The relation label matters: the agent is
    told which item is only loosely connected, so it can dismiss it cheaply."""
    if not memories:
        return "(nothing comes to mind)"
    lines = []
    for memory in memories:
        label = {"relevant": "recalled", "weak": "faintly connected", "random": "surfaced unbidden"}.get(
            memory.get("relation", "relevant"), "recalled"
        )
        lines.append(f"[#{memory['id']} {label}] {memory['content']}")
    return "\n".join(lines)
