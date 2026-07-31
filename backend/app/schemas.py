"""JSON schemas for structured stream output, plus defensive coercion.

LM Studio must be given non-strict schemas (strict mode deadlocks reasoning models), so
the model can still deviate. Every schema therefore has a matching coercion function
that produces a well-formed dict no matter what came back.
"""

from __future__ import annotations

from typing import Any, Sequence

Schema = dict[str, Any]


def _obj(props: dict[str, Any], required: Sequence[str]) -> Schema:
    return {
        "type": "object",
        "properties": props,
        "required": list(required),
        "additionalProperties": False,
    }


_STR = {"type": "string"}
_BOOL = {"type": "boolean"}
_NUM = {"type": "number"}
_STR_LIST = {"type": "array", "items": {"type": "string"}}
_INT_LIST = {"type": "array", "items": {"type": "integer"}}

# Concepts and links are extracted from the same call that produced the thought, so the
# graph costs no extra inference. `concepts` are short proper names for things, never
# sentences; `links` are the claims that connect two of them.
_CONCEPT_LIST = {
    **_STR_LIST,
    "description": "2-5 short names for the specific things this is about, e.g. 'Varun',"
                   " 'naming as ownership'. Never a sentence, never a placeholder.",
}
_LINK_LIST = {
    "type": "array",
    "items": _obj(
        {
            "from": {**_STR, "description": "A concept name."},
            "to": {**_STR, "description": "Another concept name."},
            "relation": {**_STR, "description": "A few words naming the actual relation."},
        },
        ["from", "to", "relation"],
    ),
    "description": "Concrete claims connecting two named concepts.",
}


FOREGROUND_SCHEMA: Schema = _obj(
    {
        "reply": {**_STR, "description": "What you say to the person. This is the only part they see."},
        "internal_note": {**_STR, "description": "A private observation about this exchange."},
        "worth_remembering": {**_STR_LIST, "description": "Facts worth keeping long-term."},
        "concepts": _CONCEPT_LIST,
        "links": _LINK_LIST,
        "confidence": _NUM,
    },
    ["reply"],
)

BACKGROUND_SCHEMA: Schema = _obj(
    {
        "thought": _STR,
        "kind": {"type": "string", "enum": ["continuation", "association", "question", "insight", "dead_end"]},
        "builds_on": _INT_LIST,
        "concepts": _CONCEPT_LIST,
        "links": _LINK_LIST,
        "novelty": _NUM,
        "worth_pursuing": _BOOL,
        "expected_gain": {**_NUM, "description": "0-1: how much another pass would change your conclusion."},
        "tell_user": _BOOL,
        "message_to_user": _STR,
    },
    ["thought", "kind", "novelty", "worth_pursuing", "expected_gain"],
)

WEAK_LINK_SCHEMA: Schema = _obj(
    {
        "connection_found": _BOOL,
        "connection": {**_STR, "description": "Empty when no real connection exists."},
        "relation": {**_STR, "description": "A few words naming the relation, if one exists."},
        "novelty": _NUM,
        "worth_storing": _BOOL,
    },
    ["connection_found", "novelty", "worth_storing"],
)

PERSON_SCHEMA: Schema = _obj(
    {
        "changed": _BOOL,
        "name": _STR,
        "what_they_seem_to_want": _STR,
        "communication_style": _STR,
        "apparent_knowledge": _STR_LIST,
        "apparent_interests": _STR_LIST,
        "open_questions_about_them": _STR_LIST,
        "their_likely_view_of_me": _STR,
        "confidence": _NUM,
        "reason": _STR,
    },
    ["changed", "confidence"],
)

SELF_SCHEMA: Schema = _obj(
    {
        "changed": _BOOL,
        "observation": _STR,
        "inference": _STR,
        "identity": _STR,
        "current_goals": _STR_LIST,
        "uncertainties": _STR_LIST,
        "long_running_questions": _STR_LIST,
        "behavioural_tendencies": _STR_LIST,
        "limitations": _STR_LIST,
        "next_action": {"type": "string", "enum": ["keep_thinking", "seek_input", "rest", "change_strategy"]},
    },
    ["changed", "observation", "next_action"],
)

DREAM_SCHEMA: Schema = _obj(
    {
        "connection": _STR,
        "concepts": _CONCEPT_LIST,
        "links": _LINK_LIST,
        "novelty": _NUM,
        "usefulness": _NUM,
        "worth_storing": _BOOL,
        "opens_question": _STR,
    },
    ["connection", "novelty", "usefulness", "worth_storing"],
)

DIGEST_SCHEMA: Schema = _obj(
    {
        "facts": _STR_LIST,
        "open_questions": _STR_LIST,
        "decisions": _STR_LIST,
        "discarded": _STR_LIST,
        "summary": _STR,
    },
    ["facts", "open_questions", "decisions", "summary"],
)

WAKE_SCHEMA: Schema = _obj(
    {
        "waking_thought": _STR,
        "resume_focus": _STR,
        "anything_to_tell_user": _BOOL,
        "message_to_user": _STR,
    },
    ["waking_thought", "resume_focus", "anything_to_tell_user"],
)


# --- coercion ----------------------------------------------------------------


# The self and person models are injected into every system prompt, so their size is fixed
# overhead in each stream's context. Cap them or the window shrinks as the agent learns.
MAX_LIST_ITEMS = 8
MAX_ITEM_CHARS = 240


def as_str(value: Any, default: str = "") -> str:
    if isinstance(value, str):
        return value.strip()
    if value is None:
        return default
    return str(value).strip()


def as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "1"}
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def as_float(value: Any, default: float = 0.5, lo: float = 0.0, hi: float = 1.0) -> float:
    try:
        return max(lo, min(hi, float(value)))
    except (TypeError, ValueError):
        return default


def as_str_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        return [as_str(v) for v in value if as_str(v)]
    return []


def as_capped_list(value: Any) -> list[str]:
    """Bounded form used for anything that ends up inside a system prompt."""
    return [item[:MAX_ITEM_CHARS] for item in as_str_list(value)][:MAX_LIST_ITEMS]


def as_int_list(value: Any) -> list[int]:
    out: list[int] = []
    for item in value if isinstance(value, list) else []:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return out


MAX_CONCEPTS = 6
MAX_LINKS = 6


def as_concepts(value: Any) -> list[str]:
    """Concept names only. Anything sentence-shaped is prose that leaked into the field."""
    out: list[str] = []
    for item in as_str_list(value):
        name = item.strip(" .,:;\"'")
        if 1 < len(name) <= 60 and len(name.split()) <= 6:
            out.append(name)
    return out[:MAX_CONCEPTS]


def as_links(value: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        source, target = as_str(item.get("from"))[:60], as_str(item.get("to"))[:60]
        relation = as_str(item.get("relation"), "relates to")[:40] or "relates to"
        if source and target and source.lower() != target.lower():
            out.append({"from": source, "to": target, "relation": relation})
    return out[:MAX_LINKS]


def coerce_foreground(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        # Model ignored the schema and just talked; treat the whole output as the reply.
        return {"reply": as_str(raw), "internal_note": "", "worth_remembering": [],
                "concepts": [], "links": [], "confidence": 0.5}
    return {
        "reply": as_str(raw.get("reply")),
        "internal_note": as_str(raw.get("internal_note")),
        "worth_remembering": as_str_list(raw.get("worth_remembering")),
        "concepts": as_concepts(raw.get("concepts")),
        "links": as_links(raw.get("links")),
        "confidence": as_float(raw.get("confidence")),
    }


def coerce_background(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    kind = as_str(data.get("kind"), "continuation")
    allowed = {"continuation", "association", "question", "insight", "dead_end"}
    return {
        "thought": as_str(data.get("thought")),
        "kind": kind if kind in allowed else "continuation",
        "builds_on": as_int_list(data.get("builds_on")),
        "concepts": as_concepts(data.get("concepts")),
        "links": as_links(data.get("links")),
        "novelty": as_float(data.get("novelty"), 0.3),
        "worth_pursuing": as_bool(data.get("worth_pursuing")),
        "expected_gain": as_float(data.get("expected_gain"), 0.3),
        "tell_user": as_bool(data.get("tell_user")),
        "message_to_user": as_str(data.get("message_to_user")),
    }


def coerce_weak_link(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    return {
        "connection_found": as_bool(data.get("connection_found")),
        "connection": as_str(data.get("connection")),
        "relation": as_str(data.get("relation"), "relates to")[:40] or "relates to",
        "novelty": as_float(data.get("novelty"), 0.2),
        "worth_storing": as_bool(data.get("worth_storing")),
    }


def coerce_person(raw: Any, previous: dict[str, Any]) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    merged = dict(previous)
    for key in ("name", "what_they_seem_to_want", "communication_style", "their_likely_view_of_me"):
        value = as_str(data.get(key))
        if value and value.lower() != "unknown":
            merged[key] = value[:MAX_ITEM_CHARS * 2]
    for key in ("apparent_knowledge", "apparent_interests", "open_questions_about_them"):
        values = as_capped_list(data.get(key))
        if values:
            merged[key] = values
    merged["confidence"] = as_float(data.get("confidence"), float(previous.get("confidence") or 0.0))
    return merged


def coerce_self(raw: Any, previous: dict[str, Any]) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    merged = dict(previous)
    identity = as_str(data.get("identity"))
    if identity and identity.lower() != "unknown":
        merged["identity"] = identity[:MAX_ITEM_CHARS * 2]
    for key in ("current_goals", "uncertainties", "long_running_questions", "behavioural_tendencies", "limitations"):
        values = as_capped_list(data.get(key))
        if values:
            merged[key] = values
    return merged


def coerce_dream(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    return {
        "connection": as_str(data.get("connection")),
        "concepts": as_concepts(data.get("concepts")),
        "links": as_links(data.get("links")),
        "novelty": as_float(data.get("novelty"), 0.3),
        "usefulness": as_float(data.get("usefulness"), 0.3),
        "worth_storing": as_bool(data.get("worth_storing")),
        "opens_question": as_str(data.get("opens_question")),
    }


def coerce_digest(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    return {
        "facts": as_str_list(data.get("facts")),
        "open_questions": as_str_list(data.get("open_questions")),
        "decisions": as_str_list(data.get("decisions")),
        "discarded": as_str_list(data.get("discarded")),
        "summary": as_str(data.get("summary")),
    }


def coerce_wake(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    return {
        "waking_thought": as_str(data.get("waking_thought")),
        "resume_focus": as_str(data.get("resume_focus")),
        "anything_to_tell_user": as_bool(data.get("anything_to_tell_user")),
        "message_to_user": as_str(data.get("message_to_user")),
    }
