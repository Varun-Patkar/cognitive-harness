"""Focused debug: runs one background tick and one dream cycle against the smoke database
and prints the raw model output, so silent no-ops can be diagnosed."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cognition import Cognition
from app.config import load_config

SANDBOX = Path(__file__).resolve().parent.parent / "data" / "smoke"


async def main() -> int:
    config = load_config()
    config.storage.db_path = str(SANDBOX / "smoke.db")
    config.storage.archive_dir = str(SANDBOX / "archive")
    if not Path(config.storage.db_path).exists():
        print("run smoke_harness.py first")
        return 1

    ctx = Cognition(config)
    await ctx.boot()

    seed = await ctx.background._find_seed()
    print(f"background seed: {seed!r}\n")
    if seed:
        memories = await ctx.memory.retrieve(seed)
        for m in memories:
            print(f"  [{m['relation']:9} sim={m['similarity']:.3f}] #{m['id']} {m['content'][:90]}")

    print("\n-- background tick --")
    out = await ctx.background.tick()
    print(f"result: {str(out)[:600]}")

    print("\n-- dream cycle --")
    dream = await ctx.consolidation.dream()
    print(f"result: {str(dream)[:600]}")

    print("\n-- events from this run --")
    for event in (await ctx.log.recent(12)):
        detail = event.get("detail") or {}
        raw = detail.get("raw")
        print(f"  #{event['id']} [{event['stream']}/{event['type']}] {str(event['content'])[:120]}")
        if raw:
            print(f"      RAW: {str(raw)[:600]}")

    await ctx.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
