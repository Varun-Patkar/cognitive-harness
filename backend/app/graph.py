"""The concept graph: named nodes, typed edges, spreading activation.

This replaces memory-to-memory association. A node is a thing the agent named
("Varun", "self-reasoning"), an edge is a labelled claim about two of them. Two
consequences matter: collisions are between concrete things rather than between
paragraphs of prose, and a neighbourhood costs a handful of tokens to show instead of
several hundred.
"""

from __future__ import annotations

import random
from typing import Any, Iterable, Sequence

from .config import MemoryConfig
from .db import Database, utcnow

MAX_LABEL_CHARS = 60
MAX_RELATION_CHARS = 40
GENERIC_LABELS = {
    # Placeholders the model reaches for when it is describing the machinery instead of
    # the subject. Admitting these turns the graph into a mirror of the prompt.
    "concept a", "concept b", "a", "b", "it", "this", "that", "the concept",
    "concept", "thing", "topic", "idea", "memory", "thought", "user", "self",
    "the user", "the person", "unknown", "none", "n/a",
}


def normalise_label(raw: Any) -> str | None:
    """Trim, bound, and reject the placeholder labels that carry no information."""
    if not isinstance(raw, str):
        return None
    label = " ".join(raw.strip().split())[:MAX_LABEL_CHARS].strip(" .,:;\"'")
    if len(label) < 2 or label.lower() in GENERIC_LABELS:
        return None
    return label


class ConceptGraph:
    def __init__(self, db: Database, cfg: MemoryConfig) -> None:
        self.db = db
        self.cfg = cfg

    # --- writing --------------------------------------------------------------

    async def upsert(self, label: str, kind: str = "concept") -> int | None:
        """Get the node id for a label, creating it if this is the first mention."""
        clean = normalise_label(label)
        if clean is None:
            return None
        now = utcnow()
        row = await self.db.fetch_one("SELECT id FROM concepts WHERE label = ?", (clean,))
        if row is not None:
            concept_id = int(row["id"])
            await self.db.execute(
                "UPDATE concepts SET mentions = mentions + 1,"
                " activation = MIN(1.0, activation + 0.15), last_activated_at = ? WHERE id = ?",
                (now, concept_id),
            )
            return concept_id
        return await self.db.execute(
            "INSERT INTO concepts (label, kind, activation, mentions, last_activated_at, created_at)"
            " VALUES (?, ?, 1.0, 1, ?, ?)",
            (clean, kind or "concept", now, now),
        )

    async def link(
        self,
        from_label: str,
        to_label: str,
        relation: str = "relates to",
        *,
        weight: float = 0.5,
        source_event_id: int | None = None,
    ) -> int | None:
        """Create or reinforce one typed edge. Repeated claims strengthen it."""
        from_id = await self.upsert(from_label)
        to_id = await self.upsert(to_label)
        if from_id is None or to_id is None or from_id == to_id:
            return None
        rel = " ".join(str(relation or "relates to").strip().split())[:MAX_RELATION_CHARS] or "relates to"
        now = utcnow()
        await self.db.execute(
            "INSERT INTO edges (from_id, to_id, relation, weight, source_event_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(from_id, to_id, relation)"
            " DO UPDATE SET weight = MIN(1.0, weight + 0.1), updated_at = excluded.updated_at",
            (from_id, to_id, rel, weight, source_event_id, now, now),
        )
        return from_id

    async def ingest(
        self,
        labels: Sequence[str],
        links: Sequence[dict[str, Any]] = (),
        *,
        memory_id: int | None = None,
        source_event_id: int | None = None,
    ) -> list[int]:
        """Fold one stream's structured output into the graph. Returns touched node ids."""
        touched: list[int] = []
        for label in labels:
            concept_id = await self.upsert(label)
            if concept_id is not None:
                touched.append(concept_id)
        for link in links:
            if not isinstance(link, dict):
                continue
            node = await self.link(
                str(link.get("from", "")),
                str(link.get("to", "")),
                str(link.get("relation", "relates to")),
                source_event_id=source_event_id,
            )
            if node is not None and node not in touched:
                touched.append(node)
        if memory_id is not None and touched:
            await self.db.execute_many(
                [
                    ("INSERT OR IGNORE INTO memory_concepts (memory_id, concept_id) VALUES (?, ?)",
                     (memory_id, concept_id))
                    for concept_id in touched
                ]
            )
        return touched

    # --- activation -----------------------------------------------------------

    async def decay(self) -> None:
        await self.db.execute(
            "UPDATE concepts SET activation = MAX(0.0, activation - ?)", (self.cfg.decay_per_tick,)
        )

    async def activate(self, concept_ids: Sequence[int], amount: float = 0.4) -> None:
        """Bump activation and let it spread outward along edges, both directions."""
        if not concept_ids:
            return
        now = utcnow()
        frontier = [(int(c), amount) for c in concept_ids]
        touched: set[int] = set()

        for _ in range(self.cfg.spread_depth):
            if not frontier:
                break
            next_frontier: list[tuple[int, float]] = []
            for concept_id, strength in frontier:
                if concept_id in touched or strength < 0.05:
                    continue
                touched.add(concept_id)
                await self.db.execute(
                    "UPDATE concepts SET activation = MIN(1.0, activation + ?), last_activated_at = ?"
                    " WHERE id = ?",
                    (strength, now, concept_id),
                )
                neighbours = await self.db.fetch_all(
                    "SELECT to_id AS other, weight FROM edges WHERE from_id = ?"
                    " UNION ALL SELECT from_id AS other, weight FROM edges WHERE to_id = ?",
                    (concept_id, concept_id),
                )
                for row in neighbours:
                    next_frontier.append(
                        (int(row["other"]), strength * self.cfg.spread_factor * float(row["weight"]))
                    )
            frontier = next_frontier

    # --- reading --------------------------------------------------------------

    async def concepts_for_memories(self, memory_ids: Iterable[int]) -> list[int]:
        ids = [int(m) for m in memory_ids]
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        rows = await self.db.fetch_all(
            f"SELECT DISTINCT concept_id FROM memory_concepts WHERE memory_id IN ({placeholders})",
            ids,
        )
        return [int(r["concept_id"]) for r in rows]

    async def neighbourhood(self, concept_ids: Sequence[int], limit: int | None = None) -> list[dict[str, Any]]:
        """Edges touching these nodes, strongest first. This is what goes in a prompt."""
        ids = [int(c) for c in concept_ids]
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        rows = await self.db.fetch_all(
            f"""
            SELECT a.label AS source, b.label AS target, e.relation, e.weight
            FROM edges e
            JOIN concepts a ON a.id = e.from_id
            JOIN concepts b ON b.id = e.to_id
            WHERE e.from_id IN ({placeholders}) OR e.to_id IN ({placeholders})
            ORDER BY e.weight DESC, e.updated_at DESC
            LIMIT ?
            """,
            [*ids, *ids, int(limit or self.cfg.graph_edges_in_prompt)],
        )
        return [dict(r) for r in rows]

    async def pick_collision(self) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Two active nodes with no edge between them. This is the serendipity engine:
        the pair is concrete and named, so 'is there a link?' is an answerable question."""
        rows = await self.db.fetch_all(
            "SELECT id, label, kind FROM concepts ORDER BY activation DESC, mentions DESC LIMIT 14"
        )
        pool = [dict(r) for r in rows]
        if len(pool) < 2:
            return None
        random.shuffle(pool)
        for index, first in enumerate(pool):
            for second in pool[index + 1:]:
                connected = await self.db.fetch_value(
                    "SELECT COUNT(*) FROM edges WHERE (from_id = ? AND to_id = ?)"
                    " OR (from_id = ? AND to_id = ?)",
                    (first["id"], second["id"], second["id"], first["id"]),
                    default=0,
                )
                if not int(connected):
                    return first, second
        return None

    async def snapshot(self, limit: int = 150) -> dict[str, Any]:
        """Nodes and edges for the graph view, capped at the most active slice."""
        node_rows = await self.db.fetch_all(
            "SELECT id, label, kind, activation, mentions, created_at FROM concepts"
            " ORDER BY activation DESC, mentions DESC LIMIT ?",
            (limit,),
        )
        nodes = [dict(r) for r in node_rows]
        ids = {int(n["id"]) for n in nodes}
        edge_rows = await self.db.fetch_all(
            "SELECT id, from_id, to_id, relation, weight FROM edges ORDER BY weight DESC LIMIT ?",
            (limit * 4,),
        )
        edges = [dict(r) for r in edge_rows if int(r["from_id"]) in ids and int(r["to_id"]) in ids]
        return {"nodes": nodes, "edges": edges}

    async def stats(self) -> dict[str, Any]:
        return {
            "concepts": int(await self.db.fetch_value("SELECT COUNT(*) FROM concepts", default=0)),
            "edges": int(await self.db.fetch_value("SELECT COUNT(*) FROM edges", default=0)),
        }


def format_graph(edges: Sequence[dict[str, Any]]) -> str:
    """Render a neighbourhood as one line per edge. Deliberately terse: this block is
    re-sent on every call, so every token it costs is paid many times over."""
    if not edges:
        return "(nothing connected yet)"
    return "\n".join(f"{e['source']} --{e['relation']}--> {e['target']}" for e in edges)
