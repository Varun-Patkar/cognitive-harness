"""Crash-equivalence test.

Boots a child process, has a conversation, then kills it with no chance to checkpoint.
Reboots and asserts the agent came back intact. `kill -9` must lose nothing that a clean
shutdown would have kept.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cognition import Cognition
from app.config import load_config

SANDBOX = Path(__file__).resolve().parent.parent / "data" / "crash"
HERE = Path(__file__).resolve()


async def child() -> None:
    """Runs in the subprocess: talk, then die abruptly."""
    config = _sandbox_config()
    ctx = Cognition(config)
    await ctx.boot()
    result = await ctx.handle_user_message(
        "Remember this exactly: the passphrase is COPPER LANTERN. Say it back to me."
    )
    await ctx.background.tick()
    print(json.dumps({"reply": result["reply"][:200]}))
    sys.stdout.flush()
    # No shutdown, no checkpoint, no cleanup. This is the whole point.
    os._exit(9)


def _sandbox_config():
    config = load_config()
    config.storage.db_path = str(SANDBOX / "crash.db")
    config.storage.archive_dir = str(SANDBOX / "archive")
    return config


async def parent() -> int:
    if SANDBOX.exists():
        shutil.rmtree(SANDBOX)

    print("starting child process…")
    process = subprocess.run(
        [sys.executable, str(HERE), "--child"], capture_output=True, text=True, timeout=600
    )
    print(f"child exited with {process.returncode} (expected 9)")
    if process.stderr.strip():
        print(f"child stderr: {process.stderr.strip()[:500]}")

    print("\nrebooting from the database the child left behind…")
    ctx = Cognition(_sandbox_config())
    boot = await ctx.boot()

    state = await ctx.state.get_harness_state()
    person = await ctx.state.get_person_model()
    messages = await ctx.foreground.window.history(50)
    events = await ctx.log.recent(50)
    status = await ctx.status()

    print(f"  detected crash        : {boot['recovered_from_crash']}")
    print(f"  generation            : {boot['generation']}")
    print(f"  chat messages kept    : {len(messages)}")
    print(f"  cognitive events kept : {len(events)}")
    print(f"  person model version  : confidence={person.get('confidence')}")
    for name, data in status["streams"].items():
        led = data["ledger"]
        print(f"  {name:14} sub={data['subsession_id']} window={led['window']} status={data['status']}")

    passphrase_kept = any("COPPER LANTERN" in (m["content"] or "") for m in messages)
    print(f"  passphrase in history : {passphrase_kept}")

    failures = []
    if process.returncode not in (9, -9):
        failures.append(f"child did not die as expected (rc={process.returncode})")
    if not boot["recovered_from_crash"]:
        failures.append("crash was not detected; shutdown_at should have been NULL")
    if not messages:
        failures.append("conversation was lost")
    if not passphrase_kept:
        failures.append("the user's message did not survive the crash")
    if not events:
        failures.append("cognitive events were lost")
    if any(data["subsession_id"] is None for data in status["streams"].values()):
        failures.append("a stream came back without a subsession")
    if state.shutdown_at is not None:
        failures.append("shutdown_at was set despite a crash")

    await ctx.shutdown()

    if failures:
        print("\nFAIL")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    if "--child" in sys.argv:
        asyncio.run(child())
    else:
        raise SystemExit(asyncio.run(parent()))
