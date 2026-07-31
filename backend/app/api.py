"""HTTP + WebSocket surface.

Everything here is for the operator. The agent has no access to any of it: no prompt
mentions the mirror, and the scratchpad is the only tool it can reach.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .cognition import Cognition
from .config import load_config
from .db import rows_to_dicts
from .events import ALL_STREAMS
from .reset import CONFIRM_PHRASE, reset_agent
from .scheduler import Scheduler


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)


class ModelRequest(BaseModel):
    chat_model: str | None = None
    embed_model: str | None = None
    context_length: int | None = Field(default=None, ge=1024)


class StreamPauseRequest(BaseModel):
    stream: str
    paused: bool


class ResetRequest(BaseModel):
    confirm: str


def create_app(config_path: str | None = None) -> FastAPI:
    config = load_config(config_path)
    ctx = Cognition(config)
    scheduler = Scheduler(ctx)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        await ctx.boot()
        await scheduler.start()
        try:
            yield
        finally:
            await scheduler.stop()
            await ctx.shutdown()

    app = FastAPI(title="Persistent Cognitive Harness", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # --- state ---------------------------------------------------------------

    @app.get("/api/state")
    async def get_state() -> dict[str, Any]:
        return {**await ctx.status(), "scheduler_error": scheduler.last_error}

    @app.get("/api/models")
    async def get_models() -> dict[str, Any]:
        return {
            "available": await ctx.refresh_models(),
            "chat": ctx.chat_model,
            "embed": ctx.embed_model,
            "context_length": config.lmstudio.context_length,
        }

    @app.post("/api/models/select")
    async def select_model(request: ModelRequest) -> dict[str, Any]:
        return await ctx.select_model(request.chat_model, request.embed_model, request.context_length)

    # --- conversation --------------------------------------------------------

    @app.post("/api/chat")
    async def chat(request: ChatRequest) -> dict[str, Any]:
        pending = await ctx.collect_pending_messages()
        result = await ctx.handle_user_message(request.message)
        scheduler.nudge()
        return {**result, "volunteered": pending}

    @app.get("/api/chat/history")
    async def chat_history(limit: int = 200) -> dict[str, Any]:
        return {"messages": await ctx.foreground.window.history(limit)}

    @app.get("/api/pending")
    async def pending_messages() -> dict[str, Any]:
        """Peek without consuming, so opening the dashboard does not mark them delivered."""
        return {"pending": await ctx.state.undelivered_messages()}

    # --- observation ---------------------------------------------------------

    @app.get("/api/events")
    async def events(limit: int = 200, stream: str | None = None, after: int | None = None) -> dict[str, Any]:
        if after is not None:
            return {"events": await ctx.log.since(after, limit)}
        return {"events": await ctx.log.recent(limit, stream)}

    @app.get("/api/provenance/{event_id}")
    async def provenance(event_id: int) -> dict[str, Any]:
        if await ctx.log.get(event_id) is None:
            raise HTTPException(404, "no such event")
        return await ctx.log.provenance(event_id)

    @app.get("/api/streams/{stream}/history")
    async def stream_history(stream: str, limit: int = 200) -> dict[str, Any]:
        if stream not in ALL_STREAMS:
            raise HTTPException(404, "no such stream")
        return {"messages": await ctx.streams[stream].window.history(limit)}

    @app.get("/api/subsessions")
    async def subsessions() -> dict[str, Any]:
        rows = await ctx.db.fetch_all("SELECT * FROM subsessions ORDER BY id DESC LIMIT 200")
        return {"subsessions": rows_to_dicts(rows)}

    @app.get("/api/digests")
    async def digests(limit: int = 50) -> dict[str, Any]:
        rows = await ctx.db.fetch_all("SELECT * FROM digests ORDER BY id DESC LIMIT ?", (limit,))
        return {"digests": rows_to_dicts(rows, ("content",))}

    @app.get("/api/memory")
    async def memory(limit: int = 100) -> dict[str, Any]:
        return {"stats": await ctx.memory.stats(), "memories": await ctx.memory.recent(limit)}

    @app.get("/api/graph")
    async def graph(limit: int = 150) -> dict[str, Any]:
        return {**await ctx.graph.snapshot(limit), "stats": await ctx.graph.stats()}

    @app.get("/api/notes")
    async def notes() -> dict[str, Any]:
        return {"notes": await ctx.scratchpad.all_notes()}

    @app.get("/api/self-model")
    async def self_model() -> dict[str, Any]:
        return {
            "current": await ctx.state.get_self_model(),
            "history": await ctx.state.model_history("self_model"),
        }

    @app.get("/api/person-model")
    async def person_model() -> dict[str, Any]:
        return {
            "current": await ctx.state.get_person_model(),
            "history": await ctx.state.model_history("person_model"),
        }

    # --- control -------------------------------------------------------------

    @app.post("/api/control/pause")
    async def pause_all() -> dict[str, Any]:
        await scheduler.pause_all()
        return await ctx.status()

    @app.post("/api/control/resume")
    async def resume_all() -> dict[str, Any]:
        await scheduler.resume_all()
        return await ctx.status()

    @app.post("/api/control/stream")
    async def pause_stream(request: StreamPauseRequest) -> dict[str, Any]:
        if request.stream not in ALL_STREAMS:
            raise HTTPException(404, "no such stream")
        return {"paused_streams": await scheduler.set_stream_paused(request.stream, request.paused)}

    @app.post("/api/control/sleep")
    async def sleep_now() -> dict[str, Any]:
        await scheduler.sleep_now()
        return await ctx.status()

    @app.post("/api/control/reset")
    async def reset(request: ResetRequest) -> dict[str, Any]:
        await scheduler.stop()
        try:
            result = await reset_agent(ctx, request.confirm)
        except ValueError as exc:
            await scheduler.start()
            raise HTTPException(400, str(exc)) from exc
        await scheduler.start()
        return result

    @app.get("/api/control/reset-phrase")
    async def reset_phrase() -> dict[str, str]:
        return {"phrase": CONFIRM_PHRASE}

    # --- live mirror ---------------------------------------------------------

    @app.websocket("/ws/mirror")
    async def mirror(websocket: WebSocket) -> None:
        await websocket.accept()
        queue = ctx.bus.subscribe()
        try:
            await websocket.send_json({"channel": "hello", "payload": await ctx.status()})
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=20.0)
                except asyncio.TimeoutError:
                    await websocket.send_json({"channel": "ping", "payload": {}})
                    continue
                await websocket.send_json(message)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            ctx.bus.unsubscribe(queue)

    app.state.cognition = ctx
    app.state.scheduler = scheduler
    return app


app = create_app()
