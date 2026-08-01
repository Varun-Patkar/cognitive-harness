"""Configuration loading. Everything tunable lives in config.yaml, never in code."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

BACKEND_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class LMStudioConfig:
    base_url: str = "http://localhost:1234"
    api_key: str = ""
    request_timeout_s: int = 180
    context_length: int = 16384
    preferred_chat_model: str | None = None
    preferred_embed_model: str | None = None
    reasoning_token_reserve: int = 900


@dataclass
class BudgetConfig:
    compress_at: float = 0.65
    rollover_at: float = 0.85
    refuse_at: float = 0.95
    reply_reserve: float = 0.15
    max_tokens_per_hour: int = 250_000


@dataclass
class LifecycleConfig:
    idle_window_minutes: int = 15
    backoff_seconds: list[int] = field(default_factory=lambda: [30, 60, 120, 300])
    active_tick_seconds: int = 20
    max_inflight: int = 1
    selfmodel_every_events: int = 12


@dataclass
class MemoryConfig:
    decay_per_tick: float = 0.02
    spread_factor: float = 0.4
    spread_depth: int = 2
    retrieve_relevant: int = 3
    retrieve_weak: int = 1
    retrieve_random: int = 1
    weak_similarity_band: tuple[float, float] = (0.15, 0.45)
    max_memories_returned: int = 8
    dedup_similarity: float = 0.93
    graph_edges_in_prompt: int = 12
    seed_pool: int = 5


@dataclass
class ScratchpadConfig:
    max_notes: int = 200
    max_note_bytes: int = 8000


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8420


@dataclass
class StorageConfig:
    db_path: str = "data/harness.db"
    archive_dir: str = "archive"


@dataclass
class Config:
    lmstudio: LMStudioConfig
    budget: BudgetConfig
    lifecycle: LifecycleConfig
    memory: MemoryConfig
    scratchpad: ScratchpadConfig
    server: ServerConfig
    storage: StorageConfig
    source_path: Path

    @property
    def db_file(self) -> Path:
        return _resolve(self.storage.db_path)

    @property
    def archive_path(self) -> Path:
        return _resolve(self.storage.archive_dir)


def _resolve(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else BACKEND_ROOT / path


def _section(raw: dict[str, Any], key: str) -> dict[str, Any]:
    return dict(raw.get(key) or {})


def load_config(path: str | Path | None = None) -> Config:
    """Read config.yaml, falling back to dataclass defaults for anything omitted."""
    config_path = Path(path) if path else BACKEND_ROOT / "config.yaml"
    raw: dict[str, Any] = {}
    if config_path.exists():
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}

    memory_raw = _section(raw, "memory")
    band = memory_raw.pop("weak_similarity_band", None)
    memory = MemoryConfig(**memory_raw)
    if band:
        memory.weak_similarity_band = (float(band[0]), float(band[1]))

    return Config(
        lmstudio=LMStudioConfig(**_section(raw, "lmstudio")),
        budget=BudgetConfig(**_section(raw, "budget")),
        lifecycle=LifecycleConfig(**_section(raw, "lifecycle")),
        memory=memory,
        scratchpad=ScratchpadConfig(**_section(raw, "scratchpad")),
        server=ServerConfig(**_section(raw, "server")),
        storage=StorageConfig(**_section(raw, "storage")),
        source_path=config_path,
    )
