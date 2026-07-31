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
from .graph import ConceptGraph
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
    def __init__(self, db: Database, client: LMStudioClient, cfg: MemoryConfig, graph: ConceptGraph) -> None:
        self.db = db
        self.client = client
        self.cfg = cfg
        self.graph = graph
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
        concepts: Sequence[str] = (),
        links: Sequence[dict[str, Any]] = (),
    ) -> int | None:
        content = content.strip()
        if not content:
            return None
        embedding = await self._embed(content)

        duplicate = await self._find_duplicate(content, embedding)
        if duplicate is not None:
            # A restated thought is not a new memory; it is evidence the old one matters.
            await self.db.execute(
                "UPDATE memories SET importance = MIN(1.0, MAX(importance, ?) + 0.05),"
                " activation = MIN(1.0, activation + 0.3), times_activated = times_activated + 1,"
                " last_activated_at = ? WHERE id = ?",
                (importance, utcnow(), duplicate),
            )
            await self.graph.ingest(concepts, links, memory_id=duplicate, source_event_id=source_event_id)
            return duplicate

        now = utcnow()
        memory_id = await self.db.execute(
            """
            INSERT INTO memories (content, kind, embedding, activation, importance,
                                  times_activated, last_activated_at, source_event_id, created_at)
            VALUES (?, ?, ?, 1.0, ?, 0, ?, ?, ?)
            """,
            (content, kind, embedding, importance, now, source_event_id, now),
        )
        await self.graph.ingest(concepts, links, memory_id=memory_id, source_event_id=source_event_id)
        return memory_id

    async def _find_duplicate(self, content: str, embedding: bytes | None) -> int | None:
        """Near-identical restatements are the main way this store fills with noise."""
        exact = await self.db.fetch_one(
            "SELECT id FROM memories WHERE LOWER(TRIM(content)) = ? LIMIT 1", (content.strip().lower(),)
        )
        if exact is not None:
            return int(exact["id"])
        vector = _from_blob(embedding)
        if vector is None:
            return None
        rows = await self.db.fetch_all(
            "SELECT id, embedding FROM memories WHERE embedding IS NOT NULL ORDER BY id DESC LIMIT 200"
        )
        for row in rows:
            other = _from_blob(row["embedding"])
            if other is not None and _cosine(vector, other) >= self.cfg.dedup_similarity:
                return int(row["id"])
        return None

    # --- activation dynamics --------------------------------------------------

    async def decay(self) -> None:
        await self.db.execute(
            "UPDATE memories SET activation = MAX(0.0, activation - ?)", (self.cfg.decay_per_tick,)
        )
        await self.graph.decay()

    async def activate(self, memory_ids: Sequence[int], amount: float = 0.5) -> None:
        """Bump these memories, then let activation spread through their concepts."""
        ids = [int(m) for m in memory_ids]
        if not ids:
            return
        now = utcnow()
        for memory_id in ids:
            await self.db.execute(
                "UPDATE memories SET activation = MIN(1.0, activation + ?),"
                " times_activated = times_activated + 1, last_activated_at = ? WHERE id = ?",
                (amount, now, memory_id),
            )
        await self.graph.activate(await self.graph.concepts_for_memories(ids), amount=amount)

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
        mean = float(await self.db.fetch_value("SELECT AVG(activation) FROM memories", default=0.0) or 0.0)
        return {"memories": total, "mean_activation": round(mean, 3), **await self.graph.stats()}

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
