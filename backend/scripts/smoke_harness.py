"""Headless end-to-end check: boot, converse, think, shut down, resume.

Uses a throwaway database so it never touches the real agent.
"""

from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cognition import Cognition
from app.config import load_config
from app.persistence import IDLE_THINKING

SANDBOX = Path(__file__).resolve().parent.parent / "data" / "smoke"


async def main() -> int:
    if SANDBOX.exists():
        shutil.rmtree(SANDBOX)
    config = load_config()
    config.storage.db_path = str(SANDBOX / "smoke.db")
    config.storage.archive_dir = str(SANDBOX / "archive")

    ctx = Cognition(config)
    boot = await ctx.boot()
    print(f"boot: generation={boot['generation']} crashed_last_run={boot['recovered_from_crash']}")
    print(f"model: {ctx.chat_model} | embed: {ctx.embed_model}")

    print("\n-- first contact --")
    result = await ctx.handle_user_message(
        "Hi. I'm not going to tell you who I am yet. What do you actually know right now?"
    )
    print(f"reply: {result['reply'][:400]}")
    print(f"recalled={len(result['recalled'])} stored={result['stored_memory_ids']}")
    print(f"tokens: prompt={result['usage']['prompt_tokens']} completion={result['usage']['completion_tokens']}")
    print(f"ledger: {result['usage']['ledger']}")

    await asyncio.sleep(0)  # let the person-model task get scheduled
    print("\n-- second turn --")
    result2 = await ctx.handle_user_message(
        "I build things late at night and I dislike hedging. Does that change anything for you?"
    )
    print(f"reply: {result2['reply'][:400]}")

    print("\n-- idle cycle --")
    ran = await ctx.run_idle_cycle(IDLE_THINKING)
    for stream, outcome in ran.items():
        summary = outcome if not isinstance(outcome, dict) else {
            k: v for k, v in outcome.items() if k in ("event_id", "kind", "novelty", "changed", "connection", "thought", "error")
        }
        print(f"  {stream}: {str(summary)[:300]}")

    status = await ctx.status()
    print("\n-- ledgers --")
    for name, data in status["streams"].items():
        led = data["ledger"]
        print(f"  {name:14} used={led['used']:6} / usable={led['usable']:6} ({led['fraction'] * 100:.1f}%)")
    print(f"memory: {status['memory']}")
    print(f"person model: {await ctx.state.get_person_model()}")

    events = await ctx.log.recent(200)
    print(f"\ncognitive events logged: {len(events)}")
    for event in events[-8:]:
        print(f"  #{event['id']} [{event['stream']}/{event['type']}] {str(event['content'])[:110]}")

    await ctx.shutdown()

    print("\n-- resume after shutdown --")
    ctx2 = Cognition(config)
    boot2 = await ctx2.boot()
    print(f"boot: generation={boot2['generation']} crashed_last_run={boot2['recovered_from_crash']}")
    person = await ctx2.state.get_person_model()
    print(f"person model survived: name={person.get('name')!r} confidence={person.get('confidence')}")
    status2 = await ctx2.status()
    for name, data in status2["streams"].items():
        print(f"  {name:14} subsession={data['subsession_id']} tokens_used={data['ledger']['used']}")
    await ctx2.shutdown()

    print("\nOK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
