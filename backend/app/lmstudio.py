"""LM Studio client.

Uses the native /api/v1/models endpoint for rich model metadata (falling back to older
APIs) and the OpenAI-compatible /v1/chat/completions endpoint for inference, because
only the latter accepts custom tools, assistant messages, and JSON-schema output.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Sequence

import httpx

from .config import LMStudioConfig

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_OPEN_THINK = re.compile(r"<think>.*", re.DOTALL | re.IGNORECASE)


class LMStudioError(RuntimeError):
    pass


@dataclass
class ModelInfo:
    key: str
    display_name: str
    kind: str                       # 'llm' | 'embedding'
    publisher: str | None = None
    quantization: str | None = None
    size_bytes: int | None = None
    max_context_length: int | None = None
    loaded: bool = False
    capabilities: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "display_name": self.display_name,
            "kind": self.kind,
            "publisher": self.publisher,
            "quantization": self.quantization,
            "size_bytes": self.size_bytes,
            "max_context_length": self.max_context_length,
            "loaded": self.loaded,
            "capabilities": self.capabilities,
        }


@dataclass
class ChatResult:
    content: str
    reasoning: str | None
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int
    model: str
    finish_reason: str | None = None

    def parse_json(self) -> Any:
        """Structured-output responses still occasionally arrive fenced or truncated."""
        text = self.content.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[-1]
            if text.rstrip().endswith("```"):
                text = text.rstrip()[:-3]
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                pass
        repaired = _close_truncated_json(text)
        if repaired is not None:
            return repaired
        raise ValueError("could not parse or repair JSON output")


def _split_reasoning(content: str, reasoning_field: str | None) -> tuple[str, str | None]:
    """Pull any inline <think> block out of the visible content."""
    reasoning_parts = [reasoning_field] if reasoning_field else []
    for match in _THINK_BLOCK.finditer(content):
        reasoning_parts.append(match.group(0)[7:-8].strip())
    cleaned = _THINK_BLOCK.sub("", content)
    # An unterminated <think> means the model ran out of budget mid-thought.
    if "<think>" in cleaned.lower():
        leftover = _OPEN_THINK.search(cleaned)
        if leftover:
            reasoning_parts.append(leftover.group(0)[7:].strip())
        cleaned = _OPEN_THINK.sub("", cleaned)
    reasoning = "\n\n".join(p for p in reasoning_parts if p) or None
    return cleaned.strip(), reasoning


def _scan_json(body: str) -> tuple[list[str], bool]:
    """Return the still-open closing tokens and whether we ended inside a string."""
    stack: list[str] = []
    in_string = False
    escaped = False
    for char in body:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]" and stack:
            stack.pop()
    return stack, in_string


def _close_truncated_json(text: str) -> Any | None:
    """Salvage output cut off by the token limit by closing whatever is still open.

    A long thought that ran out of budget is worth keeping in truncated form; throwing it
    away would turn a partial insight into a silent no-op.
    """
    start = text.find("{")
    if start == -1:
        return None
    candidate = text[start:]
    for _ in range(4):
        stack, in_string = _scan_json(candidate)
        attempt = candidate + ('"' if in_string else "") + "".join(reversed(stack))
        try:
            return json.loads(attempt)
        except json.JSONDecodeError:
            # Drop the trailing incomplete member and try again.
            cut = candidate.rstrip().rstrip(",").rfind(",")
            if cut <= 0:
                return None
            candidate = candidate[:cut]
    return None


class LMStudioClient:
    def __init__(self, cfg: LMStudioConfig) -> None:
        self.cfg = cfg
        headers = {"Content-Type": "application/json"}
        if cfg.api_key:
            headers["Authorization"] = f"Bearer {cfg.api_key}"
        self._client = httpx.AsyncClient(
            base_url=cfg.base_url.rstrip("/"),
            timeout=httpx.Timeout(cfg.request_timeout_s, connect=10.0),
            headers=headers,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def health(self) -> bool:
        try:
            await self.list_models()
            return True
        except Exception:
            return False

    # --- discovery ------------------------------------------------------------

    async def list_models(self) -> list[ModelInfo]:
        for path, parser in (
            ("/api/v1/models", _parse_native_models),
            ("/api/v0/models", _parse_native_models),
            ("/v1/models", _parse_openai_models),
        ):
            try:
                resp = await self._client.get(path)
                if resp.status_code != 200:
                    continue
                models = parser(resp.json())
                if models:
                    return models
            except httpx.HTTPError:
                continue
        raise LMStudioError(
            f"No model list available from LM Studio at {self.cfg.base_url}. Is the server running?"
        )

    # --- inference ------------------------------------------------------------

    async def chat(
        self,
        model: str,
        messages: Sequence[dict[str, Any]],
        *,
        max_tokens: int,
        temperature: float = 0.8,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "response",
        stop: Sequence[str] | None = None,
    ) -> ChatResult:
        payload: dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if stop:
            payload["stop"] = list(stop)
        if json_schema is not None:
            # strict=True makes reasoning models loop forever: the grammar blocks the
            # closing </think> tag, so content never arrives. Non-strict still steers well.
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": False, "schema": json_schema},
            }

        started = time.perf_counter()
        resp = await self._client.post("/v1/chat/completions", json=payload)
        latency_ms = int((time.perf_counter() - started) * 1000)
        if resp.status_code != 200:
            raise LMStudioError(f"chat/completions {resp.status_code}: {resp.text[:400]}")

        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content, reasoning = _split_reasoning(
            message.get("content") or "", message.get("reasoning_content") or message.get("reasoning")
        )
        usage = data.get("usage") or {}
        return ChatResult(
            content=content,
            reasoning=reasoning,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=latency_ms,
            model=data.get("model") or model,
            finish_reason=choice.get("finish_reason"),
        )

    async def embed(self, model: str, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        resp = await self._client.post("/v1/embeddings", json={"model": model, "input": list(texts)})
        if resp.status_code != 200:
            raise LMStudioError(f"embeddings {resp.status_code}: {resp.text[:400]}")
        items = sorted(resp.json().get("data") or [], key=lambda d: d.get("index", 0))
        return [list(item.get("embedding") or []) for item in items]


def _parse_native_models(payload: Any) -> list[ModelInfo]:
    entries = payload.get("models") if isinstance(payload, dict) else None
    if entries is None and isinstance(payload, dict):
        entries = payload.get("data")
    out: list[ModelInfo] = []
    for entry in entries or []:
        key = entry.get("key") or entry.get("id")
        if not key:
            continue
        quant = entry.get("quantization")
        out.append(
            ModelInfo(
                key=key,
                display_name=entry.get("display_name") or key,
                kind=entry.get("type") or "llm",
                publisher=entry.get("publisher"),
                quantization=quant.get("name") if isinstance(quant, dict) else quant,
                size_bytes=entry.get("size_bytes"),
                max_context_length=entry.get("max_context_length"),
                loaded=bool(entry.get("loaded_instances")) or entry.get("state") == "loaded",
                capabilities=entry.get("capabilities") or {},
            )
        )
    return out


def _parse_openai_models(payload: Any) -> list[ModelInfo]:
    out: list[ModelInfo] = []
    for entry in (payload or {}).get("data") or []:
        key = entry.get("id")
        if not key:
            continue
        out.append(ModelInfo(key=key, display_name=key, kind="llm"))
    return out
