"""Nuclear reset.

Archives the current database, then erases everything: memories, associations, events,
subsessions, digests, notes, and both models. The agent reboots as a genuine blank that
knows only its own architecture. Restarting the process never does this; only this does.
"""

from __future__ import annotations

import asyncio
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .cognition import Cognition
from .db import utcnow
from .events import log_system_event
from .persistence import DORMANT

CONFIRM_PHRASE = "ERASE EVERYTHING"

# Order matters: referencing tables must be emptied before the tables they point at,
# or `PRAGMA foreign_keys = ON` aborts the wipe. `associations` is the pre-graph table;
# it is listed so databases created before the concept graph can still be erased.
_TABLES_TO_WIPE = (
    "usage_log",
    "pending_messages",
    "notes",
    "memory_concepts",
    "associations",
    "edges",
    "memories",
    "cognitive_events",
    "messages",
    "stream_state",
    "subsessions",
    "digests",
    "concepts",
    "self_model",
    "person_model",
)


async def _present(ctx: Cognition, tables: tuple[str, ...]) -> list[str]:
    rows = await ctx.db.fetch_all("SELECT name FROM sqlite_master WHERE type = 'table'")
    existing = {str(r["name"]) for r in rows}
    return [table for table in tables if table in existing]


async def archive_database(ctx: Cognition) -> Path:
    """Checkpoint the WAL so the copied file is complete, then snapshot it."""
    await ctx.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    archive_dir = ctx.config.archive_path
    archive_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    target = archive_dir / f"harness_{stamp}.db"
    await asyncio.to_thread(shutil.copy2, ctx.config.db_file, target)
    return target


async def reset_agent(ctx: Cognition, confirm: str) -> dict[str, Any]:
    if confirm != CONFIRM_PHRASE:
        raise ValueError(f"reset requires the exact phrase: {CONFIRM_PHRASE}")

    archived = await archive_database(ctx)
    generation = (await ctx.state.get_harness_state()).generation + 1

    await ctx.db.execute_many(
        [
            *[(f"DELETE FROM {table}", ()) for table in await _present(ctx, _TABLES_TO_WIPE)],
            ("DELETE FROM sqlite_sequence", ()),
            (
                """
                UPDATE harness_state SET
                    generation = ?, born_at = ?, lifecycle_mode = ?,
                    last_user_activity_at = NULL, last_tick_at = NULL,
                    last_boot_at = NULL, shutdown_at = NULL,
                    global_paused = 0, paused_streams = '[]',
                    tokens_this_hour = 0, hour_bucket = NULL
                WHERE id = 1
                """,
                (generation, utcnow(), DORMANT),
            ),
        ]
    )

    # Rebuild the blank slate and reattach every stream to a fresh, empty window.
    await ctx.state.ensure_initialised(ctx.config.lmstudio.context_length)
    await ctx.state.seed_blank_models()
    for stream in ctx.streams.values():
        stream.window.subsession_id = None
        stream.ledger.reset(0)
        await stream.hydrate()

    await log_system_event(
        ctx.log,
        "reset",
        f"Agent erased. Generation {generation} begins.",
        {"generation": generation, "archived_to": str(archived)},
    )
    ctx.bus.publish("reset", {"generation": generation, "archived_to": str(archived)})
    return {"generation": generation, "archived_to": str(archived)}
