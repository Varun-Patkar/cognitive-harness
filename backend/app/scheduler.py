"""The cognitive scheduler.

A single loop decides the lifecycle mode from persisted user-activity time, runs one idle
cycle when due, and sleeps otherwise. It holds no state of its own: everything it needs is
read from SQLite each pass, so killing the process loses nothing.
"""

from __future__ import annotations

import asyncio
from typing import Any

from .cadence import CadencePolicy, build_policy, in_seconds, now_utc, seconds_until
from .cognition import Cognition
from .db import parse_ts, utcnow
from .events import log_system_event
from .persistence import ACTIVE, DORMANT, IDLE_THINKING


class Scheduler:
    def __init__(self, ctx: Cognition, policy: CadencePolicy | None = None) -> None:
        self.ctx = ctx
        self.policy = policy or build_policy(ctx.config.lifecycle)
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._stopping = False
        self.last_error: str | None = None

    # --- control --------------------------------------------------------------

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._loop(), name="cognitive-scheduler")

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    def nudge(self) -> None:
        """Interrupt the current sleep, e.g. because the user just spoke."""
        self._wake.set()

    async def pause_all(self) -> None:
        await self.ctx.state.update_harness(global_paused=True)
        await log_system_event(self.ctx.log, "pause_all", "All cognition paused by operator.")
        self.nudge()

    async def resume_all(self) -> None:
        await self.ctx.state.update_harness(global_paused=False)
        await log_system_event(self.ctx.log, "resume_all", "Cognition resumed.")
        self.nudge()

    async def set_stream_paused(self, stream: str, paused: bool) -> list[str]:
        state = await self.ctx.state.get_harness_state()
        current = set(state.paused_streams)
        current.add(stream) if paused else current.discard(stream)
        await self.ctx.state.update_harness(paused_streams=sorted(current))
        await self.ctx.state.update_stream(stream, status="paused" if paused else "idle")
        self.nudge()
        return sorted(current)

    async def sleep_now(self) -> None:
        """Force DORMANT immediately without waiting out the idle window."""
        await self.ctx.state.update_harness(lifecycle_mode=DORMANT, last_user_activity_at=None)
        await log_system_event(self.ctx.log, "sleep_now", "Operator put the harness to sleep.")
        self.nudge()

    # --- loop -----------------------------------------------------------------

    async def _loop(self) -> None:
        try:
            await self._run_wake_if_needed()
        except Exception as exc:
            self.last_error = str(exc)

        while not self._stopping:
            delay = 5.0
            try:
                delay = await self._one_pass()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = str(exc)
                await log_system_event(self.ctx.log, "error", f"scheduler pass failed: {exc}")
            await self._sleep(delay)

    async def _sleep(self, seconds: float) -> None:
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=max(0.5, seconds))
        except asyncio.TimeoutError:
            pass

    async def _one_pass(self) -> float:
        state = await self.ctx.state.get_harness_state()
        mode = self.policy.mode_for(parse_ts(state.last_user_activity_at), now_utc())

        if mode != state.lifecycle_mode:
            await self.ctx.state.update_harness(lifecycle_mode=mode)
            self.ctx.bus.publish("lifecycle", {"mode": mode, "at": utcnow()})

        if state.global_paused or mode == DORMANT:
            return 5.0

        stream_state = await self.ctx.state.get_stream_state("background")
        wait = seconds_until(parse_ts(stream_state.next_tick_at))
        if wait > 0.5:
            return min(wait, 30.0)

        ran = await self.ctx.run_idle_cycle(mode)
        self.ctx.bus.publish("idle_cycle", {"mode": mode, "ran": _summarise(ran)})

        delay, next_step = self.policy.next_delay(mode, stream_state.backoff_step)
        await self.ctx.state.update_stream(
            "background", next_tick_at=in_seconds(delay).isoformat(), backoff_step=next_step
        )
        return min(delay, 30.0)

    async def _run_wake_if_needed(self) -> None:
        """A boot after any real gap gets a reorientation pass before the user appears."""
        state = await self.ctx.state.get_harness_state()
        if state.global_paused or not self.ctx.chat_model:
            return
        reference = state.last_tick_at or state.shutdown_at
        if reference is None:
            return
        gap = (now_utc() - (parse_ts(reference) or now_utc())).total_seconds()
        if gap < 300:
            return
        result = await self.ctx.run_wake_cycle()
        if result:
            self.ctx.bus.publish("wake", result)


def _summarise(ran: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in ran.items():
        if isinstance(value, dict):
            out[key] = {k: value.get(k) for k in ("event_id", "kind", "novelty", "changed", "error") if k in value}
        else:
            out[key] = bool(value)
    return out
