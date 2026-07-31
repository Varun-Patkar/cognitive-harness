# AGENTS.md

Guidance for AI assistants working on this repository.

## What this is

A persistent cognitive harness around a local LLM served by LM Studio. Five streams run
over one SQLite database. The database is the agent; the process is disposable.

## Inviolable rules

1. **The agent must not learn it is observed.** Nothing in `app/prompts.py`, any schema
   description, or any tool may mention the dashboard, the event log, the WebSocket
   mirror, a creator, or the fact that this is an experiment. The user is introduced to it
   as an ordinary person. Grep before shipping prompt changes:
   `dashboard|observ|mirror|creator|experiment|logged` inside `app/prompts.py`.
2. **Raw history is never deleted.** Compression and rollover only flip `messages.active`
   and add digests. Any change that deletes from `messages`, `cognitive_events`, or
   `memories` outside of `app/reset.py` is a bug.
3. **No new tools without explicit consent.** The scratchpad is the entire tool surface.
   No shell, no network, no filesystem.
4. **Nothing resumable may live only in memory.** If you add scheduler or stream state,
   it must be written to `harness_state` or `stream_state` and restored in `hydrate()`.
   `kill -9` and a graceful shutdown must produce identical state.
5. **Never silently truncate a prompt.** The ledger compresses, rolls over, or raises
   `BudgetExhausted`. It does not drop messages to make something fit.
6. **Failures must be visible.** A stream that produces nothing emits an event saying so.
   Silent `None` returns are how you end up flying blind.

## LM Studio constraints (verified 0.4.20)

- Use OpenAI-compat `POST /v1/chat/completions`. The native `/api/v1/chat` cannot accept
  assistant messages or custom tools.
- `response_format.json_schema.strict` **must be `false`**. With `strict: true`, reasoning
  models loop forever inside `<think>` because the grammar blocks the closing tag.
- Reasoning cannot be disabled over the API on Qwen3.5. `chat_template_kwargs`,
  `/no_think`, and `reasoning.effort` are all ignored. Budget for it via
  `lmstudio.reasoning_token_reserve` and capture `reasoning_content` separately. Reasoning
  is never re-injected into context.
- `usage.prompt_tokens` is returned and is the token ledger's ground truth.
- Chat templates require a **single leading system message**. `Stream.call` hoists all
  system-role window rows into one block; do not undo this.
- `models[].max_context_length` is the model's maximum, not the loaded context length.
  Never use it as a ledger limit; use `lmstudio.context_length` from config.

## Token ledger

`used` = the model's reported `prompt_tokens` plus the reply appended after it. The system
prompt is regenerated every call and is already inside `prompt_tokens`, so it must **not**
be added to `pending` as well — doing that inflates the fill and fires rollover every turn.
`pending` is only the new user text.

## Layout

```
backend/app/
  config.py persistence.py db.py schema.sql   durability contract
  lmstudio.py                                 client, discovery, JSON salvage
  events.py                                   cognitive events + observer bus
  context.py                                  TokenLedger, compression, rollover
  memory.py                                   activation, retrieval mixer
  graph.py                                    concept nodes, typed edges, spreading
  prompts.py schemas.py                       what the agent is told, what it returns
  streams/                                    one file per stream
  lifecycle via cadence.py + scheduler.py
  cognition.py                                the container everything hangs off
  api.py reset.py main.py                     operator surface
  tools/scratchpad.py                         the only tool
backend/scripts/                              verification scripts
dashboard/src/                                read-only mirror
```

## Conventions

- Only three markdown files exist: `README.md`, `ARCHITECTURE.md`, and this one. Do not
  create more.
- Files stay under 500 meaningful lines; split rather than grow.
- Timestamps are ISO-8601 UTC strings everywhere.
- Config lives in `config.yaml`, never hardcoded.
- Run `scripts/soak_saturation.py` after touching anything in `context.py` or
  `streams/base.py`.
