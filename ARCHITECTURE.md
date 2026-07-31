# Architecture

## What this thing is

Most chat assistants are a function call. A message goes in, a reply comes out, and
between the two the program holds nothing. If you close the tab, everything that was
"thinking" evaporates, because nothing was thinking — the model was briefly evaluated and
then discarded.

This is an attempt at the opposite. A local language model is wrapped in a harness that
gives it the things a mind needs and a chat endpoint does not:

- **Continuity.** It exists between your messages. When you are not talking to it, it is
  still working through whatever it was left holding.
- **Finitude.** Its attention and its context are limited, it knows they are limited, and
  it has to decide what to spend them on. A thought that isn't going anywhere is allowed
  to stop.
- **Memory that can fail.** Recall is associative and imperfect. Sometimes the thing it
  needs doesn't surface; sometimes something barely related surfaces instead. That
  imprecision is deliberate — it is the mechanism that lets unrelated ideas collide.
- **A model of itself and of you.** Both are revised over time by streams whose only job
  is to revise them.

The central design claim is this: **the database is the agent, and the process is
disposable.** Everything that matters — memories, the concept graph, open questions,
half-finished thoughts, both self-models, the exact position of every context window —
lives in one SQLite file. You can `kill -9` the server mid-thought and restart it, and the
agent resumes from where it was. Nothing important is ever only in RAM.

There is one more rule, and it is absolute: **the agent must never learn it is being
observed.** There is a dashboard, an event log, and a live mirror of everything it thinks,
but no prompt mentions any of it. It is told the truth about its own architecture, because
self-knowledge without that is meaningless, and told nothing about the mirror, the
experiment, or a creator. The person it talks to is introduced as an ordinary person.

---

## System map

```mermaid
flowchart LR
    subgraph Observer["Observer surface (agent cannot reach any of this)"]
        DASH["React dashboard"]
        API["FastAPI + WebSocket mirror"]
    end

    subgraph Core["The harness"]
        SCHED["Scheduler<br/>decides when to think"]
        COG["Cognition<br/>the container"]
        STREAMS["Five streams of thought"]
        SERVICES["Ledger · Memory · Graph · Events"]
    end

    subgraph External["Outside the process"]
        LMS["LM Studio<br/>local model server"]
        DB[("SQLite<br/>the agent itself")]
    end

    DASH <--> API
    API --> COG
    SCHED --> COG
    COG --> STREAMS
    STREAMS --> SERVICES
    STREAMS --> LMS
    SERVICES --> DB
    COG --> DB
    SERVICES -. "read-only mirror" .-> API
```

The arrows into `LM Studio` are the only inference. The arrows into `SQLite` are the only
durable state. Everything else is orchestration.

---

## The five streams

A "stream" is one line of thinking with its own context window, its own position in the
database, and its own budget. They share memory and the concept graph; they do not share
context. Each one is a subclass of `Stream` and talks to the model through exactly one
method, `Stream.call`.

| Stream | What it does | When it runs |
| --- | --- | --- |
| `foreground` | The conversation itself | When you send a message |
| `person` | Revises the model of you, from the exchange that just happened | After each reply, detached |
| `background` | Continues unresolved thoughts; tests unconnected concept pairs for a real relation | On the idle cadence |
| `selfmodel` | Revises the model of itself, from what it has recently been doing | While idle |
| `consolidation` | The dream cycle (drifts across four unrelated memories) and the wake cycle (reorients after a gap) | While idle, and once on boot after a real gap |

Note the ordering in the foreground path: you are answered *first*, and only then does the
`person` stream look at the exchange. Modelling you is never allowed to delay talking
to you.

---

## Lifecycle

The agent is not always awake. The scheduler derives its mode on every pass from one
persisted timestamp — the last time you spoke — so the mode survives a restart without
being stored as a fact that could go stale.

```mermaid
stateDiagram-v2
    [*] --> DORMANT
    DORMANT --> ACTIVE: you send a message
    ACTIVE --> IDLE_THINKING: 2 minutes of silence
    IDLE_THINKING --> ACTIVE: you send a message
    IDLE_THINKING --> DORMANT: idle window elapses (default 15 min)
    DORMANT --> DORMANT: poll only, no inference

    note right of ACTIVE
        Background thinks on a fast tick.
        Most capacity goes to the conversation.
    end note

    note right of IDLE_THINKING
        Background, self-model, and dream all run,
        on a widening backoff: 30s, 60s, 120s, 300s.
    end note

    note right of DORMANT
        Nothing runs. Nothing is burned overnight.
        The next boot after a gap triggers a wake cycle.
    end note
```

`DORMANT` matters: without it, an idle harness quietly spends tokens forever. The wake
cycle exists because coming back from `DORMANT` is a genuine discontinuity, and the agent
is told so — it is instructed not to pretend to a continuity of experience it did not
have.

---

## What happens when you send a message

```mermaid
sequenceDiagram
    participant You
    participant API
    participant FG as Foreground stream
    participant MEM as Memory + Graph
    participant LM as LM Studio
    participant DB as SQLite
    participant P as Person stream

    You->>API: POST /api/chat
    API->>API: collect anything the agent queued while you were away
    API->>FG: respond(message)
    FG->>MEM: retrieve(message)
    MEM-->>FG: 3 relevant + 1 weakly related + 1 random, plus graph neighbourhood
    FG->>FG: check the token ledger, compress or roll over if needed
    FG->>DB: append user turn
    FG->>LM: chat completion (JSON schema)
    LM-->>FG: reply + concepts + links + reasoning trace
    FG->>DB: append assistant turn, log a cognitive event
    FG->>MEM: store what is worth remembering, fold concepts into the graph
    FG-->>You: reply (plus anything volunteered)
    API-)P: observe the exchange (detached, after you have your answer)
    P->>DB: new version of the person model, only if evidence supports it
```

The reasoning trace the model emits is captured and stored, but is **never** fed back into
context. It is evidence for the observer, not material for the next turn.

---

## The idle cycle

```mermaid
flowchart TD
    START["Scheduler pass"] --> MODE{"Mode?"}
    MODE -->|DORMANT or paused| WAIT["Sleep 5s"]
    MODE -->|ACTIVE or IDLE_THINKING| DUE{"Is the next tick due?"}
    DUE -->|no| WAIT
    DUE -->|yes| BUDGET{"Within the hourly token budget?"}
    BUDGET -->|no| WAIT
    BUDGET -->|yes| DECAY["Decay activation across memories and concepts"]
    DECAY --> BG["background.tick()"]
    BG --> IDLEONLY{"IDLE_THINKING?"}
    IDLEONLY -->|no| PERSIST["Write next_tick_at and backoff step to SQLite"]
    IDLEONLY -->|yes| SELF["selfmodel.tick()"]
    SELF --> DREAM["consolidation.dream()"]
    DREAM --> PERSIST
    PERSIST --> WAIT
```

The scheduler holds no state of its own. `next_tick_at` and `backoff_step` are read from
and written to the database every pass, which is why a hard kill and a graceful shutdown
produce identical resumable state.

---

## Context: the token ledger

A finite context window is the harness's hardest constraint, and the rule is: **never
silently truncate.** A prompt that will not fit causes compression, then rollover, then a
refusal — never a quietly dropped message.

The ledger splits the prompt into two parts, and the distinction is the whole trick:

- **Overhead** — the system prompt. Regenerated on every call, roughly constant, and *not
  reclaimable*. Rolling over does not shrink it.
- **Window** — the conversation so far. Compression and rollover can reclaim this.

Thresholds are measured against the reclaimable part only. Measured against the total, a
large system prompt would trip rollover on every single turn while freeing nothing.

```mermaid
flowchart LR
    CALC["fraction = (window + pending) / reclaimable"] --> C1{"≥ 0.65?"}
    C1 -->|no| GO["Send the prompt"]
    C1 -->|yes| COMPRESS["Compress: fold the oldest half<br/>into a digest, deactivate those rows"]
    COMPRESS --> C2{"≥ 0.85?"}
    C2 -->|no| GO
    C2 -->|yes| ROLL["Roll over: close this subsession,<br/>open a new one seeded by the digest"]
    ROLL --> C3{"≥ 0.95?"}
    C3 -->|no| GO
    C3 -->|yes| REFUSE["Raise BudgetExhausted<br/>(visible, never silent)"]
```

`window` is derived from the token count the model itself reports, so it is measured
rather than guessed.

**Compression** deactivates messages; it does not delete them. **Rollover** closes a
subsession and opens the next one, seeded only by a digest — so the agent continues from a
summary of its own earlier thinking rather than the original, and it is told that digests
are genuine but lossy. Every raw message stays in the database forever and stays queryable
by the observer.

There is one more escape hatch: `Stream.probe()`. Cheap throwaway questions ("is there a
real relation between these two things?") run as stateless one-shots that never enter any
window. Routing them through the normal path meant a throwaway "no" permanently consumed
context in the stream that asked it.

---

## Memory and the concept graph

Memory has two layers, and the split is what keeps association concrete.

**The prose layer** (`memories`) holds things worth keeping in the agent's own words, with
an activation level that decays over time and an embedding for similarity search.

**The graph layer** (`concepts`, `edges`) holds *named things* and *labelled claims about
them*: `Varun --named--> JARVIS`. This is the part that replaced memory-to-memory
association, for two reasons. First, when the nodes are whole paragraphs, every
association is paragraph-to-paragraph, and the agent can only produce vacuous output like
"these two ideas are complementary." When the nodes are named things, "is there a relation
between X and Y?" is an answerable question. Second, a neighbourhood costs a handful of
tokens to show, where the equivalent prose costs hundreds.

Concepts and links are extracted from the same model call that produced the thought — they
are fields on the JSON schema every stream already returns — so the graph costs no extra
inference.

```mermaid
erDiagram
    MEMORIES ||--o{ MEMORY_CONCEPTS : "is about"
    CONCEPTS ||--o{ MEMORY_CONCEPTS : "appears in"
    CONCEPTS ||--o{ EDGES : "from"
    CONCEPTS ||--o{ EDGES : "to"
    COGNITIVE_EVENTS ||--o{ MEMORIES : "produced"

    COGNITIVE_EVENTS {
        int id
        string type
        string content
        int parent_id "another event: what this grew out of"
        string source_ids "the memories and events behind it"
    }
    MEMORIES {
        int id
        string content
        string kind "episodic / semantic / question"
        blob embedding
        float activation "decays every tick"
        float importance
    }
    CONCEPTS {
        int id
        string label "a name, never a sentence"
        string kind
        float activation
        int mentions
    }
    EDGES {
        int from_id
        int to_id
        string relation "the actual claim"
        float weight "grows when restated"
    }
```

### Retrieval is deliberately imprecise

```mermaid
flowchart TD
    Q["A query: your message, or the current thought"] --> EMB["Embed and score every memory"]
    EMB --> R["Take the 3 most relevant"]
    EMB --> W["Take 1 from the weak band<br/>(similarity 0.15 – 0.45)"]
    EMB --> X["Take 1 recently-active at random"]
    R --> LABEL["Label each one honestly:<br/>recalled / faintly connected / surfaced unbidden"]
    W --> LABEL
    X --> LABEL
    LABEL --> GRAPH["Attach the concept neighbourhood of what surfaced"]
    GRAPH --> SPREAD["Activate what was returned,<br/>activation spreads along edges"]
    SPREAD --> PROMPT["Into the prompt"]
```

The weak and random picks are the serendipity mechanism. The agent is told which items are
only loosely connected precisely so it can dismiss them cheaply — and a cheap, honest "no"
is what makes the rare "yes" worth having.

Three failure modes had to be designed out:

- **The argmax loop.** Retrieval re-activates whatever it returns, so always seeding from
  the most-activated memory meant the top memory stayed the top memory and the background
  stream spent its life re-reading its own last output. Seeds are now sampled from the top
  of the pool.
- **Self-reference.** The stream's own recent output is excluded from seed selection,
  otherwise it thinks about its thought about its thought.
- **The hairball.** Edges come only from explicit claims the agent would defend, not from
  "everything retrieved links to everything stored." Untyped links between everything make
  spreading activation meaningless.

Near-identical memories are also detected on write: a restated thought reinforces the
existing memory rather than inserting a copy.

---

## Cognitive events and provenance

Every thought the agent has is appended to `cognitive_events` — including the dull ones.
A stream that produced nothing emits an event saying so. This is not decoration: a stream
that fails silently is how you end up flying blind, unable to tell "thinking quietly" from
"broken twenty minutes ago."

Events carry a `parent_id` and a list of `source_ids`, which makes any conclusion
walkable backwards through the memories and earlier events that led to it. The dashboard's
provenance viewer is a read of that structure.

```mermaid
flowchart BT
    M1["memory #12"] --> T1["thought #48"]
    M2["memory #31"] --> T1
    T1 --> T2["insight #52"]
    A1["association #50<br/>(from a concept collision)"] --> T2
    T2 --> Q["queued message to you"]
```

---

## Durability

| Where the state lives | What it holds |
| --- | --- |
| `harness_state` | Lifecycle mode, last user activity, hourly token bucket, pause flags, model selection |
| `stream_state` | Per-stream subsession, tokens used, next tick, backoff step, and any suspended half-finished thought |
| `subsessions` / `messages` / `digests` | Every context window that ever existed, and every message in it |
| `memories` / `concepts` / `edges` | What it knows and how it connects |
| `cognitive_events` | Everything it thought, forever |

The contract: **nothing resumable may live only in memory.** If new scheduler or stream
state is added, it must be written to `harness_state` or `stream_state` and restored in
`hydrate()`. A crash and a clean shutdown must be indistinguishable on the next boot —
except that the harness notices the difference and says so.

Raw history is never deleted. The only thing that erases anything is the explicit reset,
which archives the whole database to a file first and then starts a genuinely blank agent
that knows only its own architecture. Restarting the process never does this.

---

## Constraints worth knowing

These are load-bearing, and most were learned the hard way against LM Studio 0.4.20:

- **Structured output must be non-strict.** With strict JSON-schema grammar, reasoning
  models loop forever inside `<think>` because the grammar blocks the closing tag. Every
  schema therefore has a matching coercion function that produces a well-formed result no
  matter what came back.
- **Reasoning cannot be turned off** on the models in use. It is budgeted for explicitly,
  captured separately, and never re-injected into context.
- **A single leading system message** is required by the chat templates, so carried-forward
  digests are hoisted into one block.
- **The model's advertised max context is not the loaded context.** The harness only
  trusts the configured number.
- **The scratchpad is the entire tool surface.** No shell, no network, no filesystem. A
  small set of named notes it can write and read, and nothing else.

---

## Where things live

```
backend/app/
  config.py persistence.py db.py schema.sql   durability contract
  lmstudio.py                                 client, model discovery, JSON salvage
  events.py                                   cognitive events + the observer bus
  context.py                                  TokenLedger, compression, rollover
  memory.py                                   activation, the retrieval mixer
  graph.py                                    concept nodes, typed edges, spreading
  prompts.py schemas.py                       what the agent is told, what it returns
  streams/                                    one file per stream
  cadence.py scheduler.py                     when it thinks
  cognition.py                                the container everything hangs off
  api.py reset.py main.py                     the operator surface
  tools/scratchpad.py                         the only tool
dashboard/src/                                the read-only mirror
```

---

## Glossary

**Stream** — one line of thinking, with its own context window and position.
**Subsession** — one contiguous context window for one stream; rollover ends one and
begins the next.
**Digest** — a compressed replacement for a span of messages, carried forward when the
originals are dropped from the prompt.
**Activation** — how "live" a memory or concept currently is. Decays every tick, rises
when touched, spreads along edges.
**Collision** — two active concepts with no edge between them, put side by side to test
whether a real relation exists. Usually it does not.
**Cognitive event** — one entry in the append-only record of everything the agent thought.
**Generation** — how many times the agent has been erased and restarted from blank. Kept
for archive naming; deliberately not displayed.
