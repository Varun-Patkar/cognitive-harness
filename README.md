# Persistent Cognitive Harness

An experiment in giving a local LLM a continuous existence instead of a request/response life.

Five cognitive streams run over one shared, durable memory. The agent keeps thinking while
you are away, builds a persistent model of itself and of you, and occasionally reaches a
thought worth volunteering when you come back. Everything it thinks is recorded with
provenance, mirrored live to a dashboard, and you can pause or erase it at any moment.

The agent knows how it is built. It does not know it is being watched.

## What actually runs

| Stream | Does | When |
|---|---|---|
| `foreground` | Talks to you | On your message |
| `person` | Updates its model of you | After each exchange |
| `background` | Continues unresolved thoughts, tests unconnected concept pairs | Idle |
| `selfmodel` | Updates what it believes about itself | Idle |
| `consolidation` | Dream cycle, and reorientation after a gap | Idle / on wake |

Supporting machinery: associative memory with activation decay and spreading, a token
ledger per stream, digest compression, subsession rollover, a persistent scratchpad, and a
scheduler with three lifecycle modes.

## Requirements

- LM Studio running with its local server on (default `http://localhost:1234`, empty API key)
- A chat model and an embedding model available
- Python 3.12, Node 20+

Verified against LM Studio 0.4.20 with `qwen3.5-9b-uncensored-hauhaucs-aggressive` at
16384 context and `text-embedding-nomic-embed-text-v1.5@q8_0`.

**Load both models manually, not via JIT.** This matters more than it sounds. LM Studio's
Auto-Evict keeps at most *one* JIT-loaded model in memory, and this harness alternates
between the chat model and the embedding model constantly — so under JIT they evict each
other on every turn. Manually loaded models are exempt from both Auto-Evict and idle TTL:

```powershell
# -c sets the loaded context length; it must match lmstudio.context_length in config.yaml
# --gpu max offloads every layer it can; -y accepts the defaults without prompting
lms load qwen3.5-9b-uncensored-hauhaucs-aggressive -c 16384 --gpu max -y
lms load text-embedding-nomic-embed-text-v1.5@q8_0 -y
lms ps          # the TTL column should be empty for both
```

Omitting `--ttl` means no TTL, so nothing unloads while the agent is idle or dormant.

To free the VRAM again — stop the harness first, or its next call will fail with no model
loaded:

```powershell
lms unload qwen3.5-9b-uncensored-hauhaucs-aggressive
lms unload text-embedding-nomic-embed-text-v1.5@q8_0

lms unload --all   # both at once, plus anything else LM Studio is holding
```

Unloading is safe at any time: nothing the agent knows lives in the model. Its memories,
concept graph, and context windows are all in SQLite, so it picks up where it left off
once the models are loaded again.

## Running it

```powershell
# once
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
cd dashboard; npm install; cd ..

# backend
cd backend; ..\.venv\Scripts\python.exe -m app.main

# dashboard, in a second terminal
cd dashboard; npm run dev
```

Then open http://localhost:5173.

## Lifecycle

```
ACTIVE ──(2 min quiet)──> IDLE_THINKING ──(15 min quiet)──> DORMANT
   ^                                                            │
   └────────────────────── you say something ───────────────────┘
```

- **ACTIVE** — conversation dominant, background gets a little capacity.
- **IDLE_THINKING** — background, self-model, and dream cycle run on a 30s → 300s backoff.
- **DORMANT** — no inference at all. The GPU goes quiet.

Shut the process down whenever you like. The database is the agent: on restart it resumes
its position, ledgers, suspended thoughts, and both models, and runs a wake cycle that
tells it how long it was gone.

## Controls

- **PAUSE ALL COGNITION** — stops every stream immediately.
- **Sleep now** — force `DORMANT` without waiting out the idle window.
- Per-stream pause toggles.
- Token-per-hour ceiling that puts everything to sleep when exceeded.
- **Reset** — archives the database to `backend/archive/`, then erases everything. The
  agent reboots as a genuine blank. This is the only thing that forgets; restarts never do.

## Not running out of context

Each stream has its own window and its own ledger, driven by the token counts LM Studio
actually reports rather than by estimates. The ledger splits the prompt in two, because
only one half can ever be freed:

- **overhead** — the system prompt (architecture, self model, person model). Regenerated
  every call, roughly constant, and *not* reclaimable.
- **window** — the conversation. This is what compression and rollover act on.

Thresholds are measured against the reclaimable window:

1. **65 %** — the oldest half is compressed into a digest of facts, open questions,
   decisions, and ruled-out approaches.
2. **85 %** — the subsession closes and a fresh one opens, seeded only by that digest plus
   the self and person models.
3. **95 %** — the harness refuses the call rather than silently dropping messages.

Raw history is never deleted; compression only changes what gets re-injected. If the
system prompt ever grows large enough to starve the window, the stream says so out loud
instead of rolling over in a loop that frees nothing.

## Not in this version

No shell, no network, no filesystem. The scratchpad is the only tool the agent has, and
every note in it is visible to you.

## Configuration

Everything tunable is in `backend/config.yaml`: context length, budget thresholds, idle
window and backoff curve, memory decay and retrieval mix, token ceiling, ports.

## Checking it works

```powershell
cd backend
..\.venv\Scripts\python.exe scripts\check_lmstudio.py     # discovery, structured output, embeddings
..\.venv\Scripts\python.exe scripts\smoke_harness.py      # boot, converse, think, shut down, resume
..\.venv\Scripts\python.exe scripts\soak_saturation.py    # forces compression and rollover
..\.venv\Scripts\python.exe scripts\debug_idle.py         # one background tick and one dream, verbose
```

## A caveat worth keeping

The text a stream produces is state generated by this harness. It is not a window into
some hidden inner monologue of the underlying model. The interesting claim here is not
that the agent is experiencing anything — it is that when it says "I had a thought while
you were gone", you can click the thought and check whether that is literally true.

## License

MIT — see [LICENSE](LICENSE). Copyright (c) 2026 Varun Anand Patkar.
