"""Idle cadence policies.

Swap the policy to change *when* the agent thinks without touching the scheduler.
The default goes quiet fifteen minutes after the last message and stops entirely
after that, so nothing is running overnight unless you ask for it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol

from .config import LifecycleConfig
from .persistence import ACTIVE, DORMANT, IDLE_THINKING


class CadencePolicy(Protocol):
    def mode_for(self, last_user_activity: datetime | None, now: datetime) -> str: ...

    def next_delay(self, mode: str, backoff_step: int) -> tuple[float, int]: ...


class WindowedBackoff:
    """ACTIVE while a conversation is warm, IDLE_THINKING on a widening backoff, then DORMANT."""

    def __init__(self, cfg: LifecycleConfig) -> None:
        self.cfg = cfg

    def mode_for(self, last_user_activity: datetime | None, now: datetime) -> str:
        if last_user_activity is None:
            return DORMANT
        elapsed = (now - last_user_activity).total_seconds()
        if elapsed <= 120:
            return ACTIVE
        if elapsed <= self.cfg.idle_window_minutes * 60:
            return IDLE_THINKING
        return DORMANT

    def next_delay(self, mode: str, backoff_step: int) -> tuple[float, int]:
        if mode == ACTIVE:
            return float(self.cfg.active_tick_seconds), 0
        if mode == IDLE_THINKING:
            curve = self.cfg.backoff_seconds or [60]
            step = min(backoff_step, len(curve) - 1)
            return float(curve[step]), min(step + 1, len(curve) - 1)
        return 5.0, 0  # DORMANT: only poll for the user returning


class FixedInterval:
    """Thinks on a constant interval regardless of user activity."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def mode_for(self, last_user_activity: datetime | None, now: datetime) -> str:
        return IDLE_THINKING

    def next_delay(self, mode: str, backoff_step: int) -> tuple[float, int]:
        return self.seconds, 0


def build_policy(cfg: LifecycleConfig) -> CadencePolicy:
    return WindowedBackoff(cfg)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def seconds_until(target: datetime | None, now: datetime | None = None) -> float:
    if target is None:
        return 0.0
    return max(0.0, (target - (now or now_utc())).total_seconds())


def in_seconds(seconds: float) -> datetime:
    return now_utc() + timedelta(seconds=seconds)
