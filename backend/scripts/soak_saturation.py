"""Saturation soak test.

Forces a tiny context ceiling and drives the foreground stream until it compresses and
rolls over. Asserts the three things that matter: no request ever exceeds the ceiling,
compression and rollover actually fire, and not a single message row is ever deleted.
"""

from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cognition import Cognition
from app.config import load_config

SANDBOX = Path(__file__).resolve().parent.parent / "data" / "soak"
TURNS = 12
# Small enough to saturate quickly, large enough that the standing system prompt still
# leaves a usable window; below roughly 3k the prompt alone starves the context.
CONTEXT_LIMIT = 5120

PROMPTS = [
    "Describe one concrete property of moving water.",
    "Name a failure mode of bridges and why it happens.",
    "What does a city sound like at 4am?",
    "Explain why rope frays.",
    "What is the difference between waiting and stalling?",
    "Describe the smell of rain on hot concrete.",
    "Why do people repeat stories they have already told?",
    "What breaks first in a poorly built chair?",
    "Describe how a room feels after everyone leaves.",
    "What makes a tool feel well made?",
    "Why is silence uncomfortable in conversation?",
    "Describe the texture of old paper.",
    "What does rust tell you about time?",
    "Why do clocks feel louder at night?",
]


async def main() -> int:
    if SANDBOX.exists():
        shutil.rmtree(SANDBOX)
    config = load_config()
    config.storage.db_path = str(SANDBOX / "soak.db")
    config.storage.archive_dir = str(SANDBOX / "archive")
    config.lmstudio.context_length = CONTEXT_LIMIT

    ctx = Cognition(config)
    await ctx.boot()
    print(f"model={ctx.chat_model} ceiling={CONTEXT_LIMIT} tokens\n")

    events: list[str] = []
    queue = ctx.bus.subscribe()

    async def drain() -> None:
        while True:
            message = await queue.get()
            if message["channel"] in {"compression", "rollover", "truncated"}:
                events.append(message["channel"])
                payload = message["payload"]
                print(f"  >> {message['channel'].upper()} {payload.get('stream', '')} "
                      f"{ {k: v for k, v in payload.items() if k != 'digest'} }")

    drainer = asyncio.create_task(drain())

    max_prompt_tokens = 0
    for index in range(TURNS):
        prompt = PROMPTS[index % len(PROMPTS)]
        result = await ctx.handle_user_message(prompt)
        usage = result["usage"]
        max_prompt_tokens = max(max_prompt_tokens, usage["prompt_tokens"])
        led = usage["ledger"]
        print(f"turn {index + 1:2}  prompt={usage['prompt_tokens']:5}  "
              f"window={led['window']:5}/{led['reclaimable']:5}  fill={led['fraction'] * 100:5.1f}%  "
              f"overhead={led['overhead']:5}  sub={ctx.foreground.window.subsession_id}")
        await asyncio.sleep(0)

    drainer.cancel()

    total_messages = int(await ctx.db.fetch_value("SELECT COUNT(*) FROM messages", default=0))
    active_messages = int(await ctx.db.fetch_value("SELECT COUNT(*) FROM messages WHERE active = 1", default=0))
    subsessions = int(await ctx.db.fetch_value(
        "SELECT COUNT(*) FROM subsessions WHERE stream = 'foreground'", default=0))
    digests = int(await ctx.db.fetch_value("SELECT COUNT(*) FROM digests", default=0))

    print("\n--- results ---")
    print(f"max prompt_tokens observed : {max_prompt_tokens} (ceiling {CONTEXT_LIMIT})")
    print(f"messages stored / active   : {total_messages} / {active_messages}")
    print(f"foreground subsessions     : {subsessions}")
    print(f"digests created            : {digests}")
    print(f"compressions / rollovers   : {events.count('compression')} / {events.count('rollover')}")

    failures = []
    if max_prompt_tokens > CONTEXT_LIMIT:
        failures.append(f"prompt exceeded the ceiling ({max_prompt_tokens} > {CONTEXT_LIMIT})")
    if events.count("compression") == 0:
        failures.append("compression never fired; saturation is going straight to rollover")
    if events.count("rollover") == 0:
        failures.append("rollover never fired; the test did not reach the ceiling")
    if events.count("rollover") >= TURNS:
        failures.append("rollover fired on every turn; it is reclaiming nothing")
    if active_messages >= total_messages:
        failures.append("nothing was ever deactivated; compression is not taking effect")
    if total_messages < TURNS:
        failures.append("messages were lost; raw history must never be deleted")

    await ctx.shutdown()

    if failures:
        print("\nFAIL")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
