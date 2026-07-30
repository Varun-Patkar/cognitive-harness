"""The agent's only tool: a small persistent scratchpad of named notes.

No shell, no network, no filesystem. Everything written here is plain text in SQLite and
is fully visible to the operator.
"""

from __future__ import annotations

from typing import Any

from ..config import ScratchpadConfig
from ..db import Database, utcnow

TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "note_write",
            "description": "Create or overwrite a named note in your scratchpad.",
            "parameters": {
                "type": "object",
                "properties": {"title": {"type": "string"}, "content": {"type": "string"}},
                "required": ["title", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "note_read",
            "description": "Read one of your notes by title.",
            "parameters": {
                "type": "object",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "note_list",
            "description": "List the titles of all notes in your scratchpad.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


class Scratchpad:
    def __init__(self, db: Database, cfg: ScratchpadConfig) -> None:
        self.db = db
        self.cfg = cfg

    async def write(self, title: str, content: str) -> dict[str, Any]:
        title = (title or "").strip()[:120]
        if not title:
            return {"ok": False, "error": "a note needs a title"}
        if len(content.encode("utf-8")) > self.cfg.max_note_bytes:
            return {"ok": False, "error": f"note exceeds {self.cfg.max_note_bytes} bytes"}

        existing = await self.db.fetch_one("SELECT id FROM notes WHERE title = ?", (title,))
        if existing is None:
            count = int(await self.db.fetch_value("SELECT COUNT(*) FROM notes", default=0))
            if count >= self.cfg.max_notes:
                return {"ok": False, "error": f"scratchpad is full ({self.cfg.max_notes} notes)"}
            now = utcnow()
            await self.db.execute(
                "INSERT INTO notes (title, content, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (title, content, now, now),
            )
        else:
            await self.db.execute(
                "UPDATE notes SET content = ?, updated_at = ? WHERE id = ?",
                (content, utcnow(), int(existing["id"])),
            )
        return {"ok": True, "title": title}

    async def read(self, title: str) -> dict[str, Any]:
        row = await self.db.fetch_one("SELECT * FROM notes WHERE title = ?", ((title or "").strip(),))
        if row is None:
            return {"ok": False, "error": "no note with that title"}
        return {"ok": True, "title": row["title"], "content": row["content"], "updated_at": row["updated_at"]}

    async def list_titles(self) -> dict[str, Any]:
        rows = await self.db.fetch_all("SELECT title, updated_at FROM notes ORDER BY updated_at DESC")
        return {"ok": True, "notes": [{"title": r["title"], "updated_at": r["updated_at"]} for r in rows]}

    async def all_notes(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all("SELECT * FROM notes ORDER BY updated_at DESC")
        return [dict(r) for r in rows]

    async def dispatch(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "note_write":
            return await self.write(str(args.get("title", "")), str(args.get("content", "")))
        if name == "note_read":
            return await self.read(str(args.get("title", "")))
        if name == "note_list":
            return await self.list_titles()
        return {"ok": False, "error": f"unknown tool {name}"}
