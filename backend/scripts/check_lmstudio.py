"""Smoke test: verifies model discovery, structured output, and embeddings against a live LM Studio."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_config
from app.lmstudio import LMStudioClient


async def main() -> int:
    cfg = load_config()
    client = LMStudioClient(cfg.lmstudio)
    try:
        models = await client.list_models()
        llms = [m for m in models if m.kind == "llm"]
        embeds = [m for m in models if m.kind == "embedding"]
        print(f"discovered {len(llms)} llm(s), {len(embeds)} embedding model(s)")
        for m in models:
            print(f"  [{m.kind:9}] {m.key:48} ctx_max={m.max_context_length} loaded={m.loaded}")

        chat_model = cfg.lmstudio.preferred_chat_model or (llms[0].key if llms else None)
        if not chat_model:
            print("no LLM available")
            return 1

        print(f"\nstructured-output round trip against {chat_model} (may JIT-load, be patient)...")
        schema = {
            "type": "object",
            "properties": {
                "thought": {"type": "string"},
                "confidence": {"type": "number"},
            },
            "required": ["thought", "confidence"],
            "additionalProperties": False,
        }
        result = await client.chat(
            model=chat_model,
            messages=[
                {"role": "system", "content": "Reply only with JSON matching the schema."},
                {"role": "user", "content": "Emit one short observation about silence."},
            ],
            max_tokens=cfg.lmstudio.reasoning_token_reserve + 300,
            json_schema=schema,
            schema_name="smoke",
        )
        print(f"  raw       : {result.content[:200]}")
        print(f"  parsed    : {result.parse_json()}")
        print(f"  reasoning : {(result.reasoning or '')[:80]!r}")
        print(f"  usage     : prompt={result.prompt_tokens} completion={result.completion_tokens}")
        print(f"  latency   : {result.latency_ms} ms   finish={result.finish_reason}")
        if result.prompt_tokens == 0:
            print("  WARNING: no prompt_tokens returned; the token ledger needs this")

        embed_model = cfg.lmstudio.preferred_embed_model or (embeds[0].key if embeds else None)
        if embed_model:
            print(f"\nembeddings against {embed_model}...")
            vectors = await client.embed(embed_model, ["a rising line", "a falling line"])
            print(f"  {len(vectors)} vector(s), dim={len(vectors[0]) if vectors else 0}")
        return 0
    finally:
        await client.aclose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
