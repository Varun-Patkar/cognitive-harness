-- Persistent Cognitive Harness schema.
-- Durability contract: the process is disposable, this database IS the agent.
-- Nothing the harness needs to resume may live only in memory.

PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;


-- Single-row table holding everything needed to rehydrate the scheduler on boot.
CREATE TABLE IF NOT EXISTS harness_state (
    id                     INTEGER PRIMARY KEY CHECK (id = 1),
    generation             INTEGER NOT NULL DEFAULT 1,   -- bumped by reset; a new generation is a new "baby"
    born_at                TEXT    NOT NULL,
    lifecycle_mode         TEXT    NOT NULL DEFAULT 'DORMANT',
    last_user_activity_at  TEXT,
    last_tick_at           TEXT,
    last_boot_at           TEXT,                          -- proves a previous process ran
    shutdown_at            TEXT,                          -- set on graceful stop; NULL implies a crash
    chat_model             TEXT,
    embed_model            TEXT,
    context_length         INTEGER NOT NULL DEFAULT 16384,
    global_paused          INTEGER NOT NULL DEFAULT 0,
    paused_streams         TEXT    NOT NULL DEFAULT '[]', -- JSON array of stream names
    tokens_this_hour       INTEGER NOT NULL DEFAULT 0,
    hour_bucket            TEXT
);


-- A subsession is one contiguous context window for one stream.
-- Rollover closes a subsession and opens the next, seeded only by a digest.
CREATE TABLE IF NOT EXISTS subsessions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    stream        TEXT    NOT NULL,
    seq           INTEGER NOT NULL,          -- 1-based index within the stream
    opened_at     TEXT    NOT NULL,
    closed_at     TEXT,
    seed_digest_id INTEGER REFERENCES digests(id),
    close_reason  TEXT,
    UNIQUE (stream, seq)
);


-- Every message ever sent to or received from the model. Never deleted.
-- `active` controls only whether it is re-injected into future prompts.
CREATE TABLE IF NOT EXISTS messages (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    subsession_id  INTEGER NOT NULL REFERENCES subsessions(id),
    stream         TEXT    NOT NULL,
    role           TEXT    NOT NULL,         -- system | user | assistant | tool
    content        TEXT    NOT NULL,
    reasoning      TEXT,                     -- separated reasoning trace, if the model emitted one
    tokens         INTEGER NOT NULL DEFAULT 0,
    active         INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_sub ON messages(subsession_id, id);
CREATE INDEX IF NOT EXISTS idx_messages_stream ON messages(stream, id);


-- Compressed replacement for a span of messages.
CREATE TABLE IF NOT EXISTS digests (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    stream         TEXT    NOT NULL,
    subsession_id  INTEGER NOT NULL,
    content        TEXT    NOT NULL,         -- JSON: facts / open_questions / decisions / discarded
    covers_from    INTEGER NOT NULL,         -- message id range compressed
    covers_to      INTEGER NOT NULL,
    tokens         INTEGER NOT NULL DEFAULT 0,
    kind           TEXT    NOT NULL,         -- 'compression' | 'rollover'
    created_at     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_digests_stream ON digests(stream, id);


-- The append-only trace of everything the agent thought. Powers the provenance graph.
CREATE TABLE IF NOT EXISTS cognitive_events (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    stream         TEXT    NOT NULL,
    type           TEXT    NOT NULL,         -- thought | association | question | insight | self_update | ...
    content        TEXT    NOT NULL,
    detail         TEXT,                     -- JSON payload of the structured output
    parent_id      INTEGER REFERENCES cognitive_events(id),
    source_ids     TEXT    NOT NULL DEFAULT '[]',  -- JSON array of contributing event/memory ids
    confidence     REAL    NOT NULL DEFAULT 0.5,
    importance     REAL    NOT NULL DEFAULT 0.5,
    subsession_id  INTEGER,
    created_at     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_stream ON cognitive_events(stream, id);
CREATE INDEX IF NOT EXISTS idx_events_parent ON cognitive_events(parent_id);


-- Associative memory with activation levels that decay and spread.
CREATE TABLE IF NOT EXISTS memories (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    content          TEXT    NOT NULL,
    kind             TEXT    NOT NULL DEFAULT 'episodic',  -- episodic | semantic | person | self
    embedding        BLOB,
    activation       REAL    NOT NULL DEFAULT 1.0,
    importance       REAL    NOT NULL DEFAULT 0.5,
    times_activated  INTEGER NOT NULL DEFAULT 0,
    last_activated_at TEXT,
    source_event_id  INTEGER REFERENCES cognitive_events(id),
    created_at       TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_activation ON memories(activation DESC);


CREATE TABLE IF NOT EXISTS associations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    from_id     INTEGER NOT NULL REFERENCES memories(id),
    to_id       INTEGER NOT NULL REFERENCES memories(id),
    weight      REAL    NOT NULL DEFAULT 0.5,
    created_at  TEXT    NOT NULL,
    UNIQUE (from_id, to_id)
);
CREATE INDEX IF NOT EXISTS idx_assoc_from ON associations(from_id);


-- Versioned models: every revision is kept so the dashboard can show drift over time.
CREATE TABLE IF NOT EXISTS self_model (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    version     INTEGER NOT NULL,
    data        TEXT    NOT NULL,            -- JSON
    reason      TEXT,
    created_at  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS person_model (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person_key  TEXT    NOT NULL DEFAULT 'user',
    version     INTEGER NOT NULL,
    data        TEXT    NOT NULL,            -- JSON
    reason      TEXT,
    created_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_person_key ON person_model(person_key, version);


-- The agent's only tool surface.
CREATE TABLE IF NOT EXISTS notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT    NOT NULL UNIQUE,
    content     TEXT    NOT NULL,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);


-- Thoughts the agent decided to tell the user; surfaced on the user's next visit.
CREATE TABLE IF NOT EXISTS pending_messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    content         TEXT    NOT NULL,
    origin_event_id INTEGER REFERENCES cognitive_events(id),
    created_at      TEXT    NOT NULL,
    delivered_at    TEXT
);


-- Per-stream resumable position. One row per stream, overwritten in place.
CREATE TABLE IF NOT EXISTS stream_state (
    stream            TEXT PRIMARY KEY,
    subsession_id     INTEGER REFERENCES subsessions(id),
    tokens_used       INTEGER NOT NULL DEFAULT 0,
    status            TEXT    NOT NULL DEFAULT 'idle',   -- idle | running | suspended | paused
    suspended_payload TEXT,                              -- JSON resume state for interrupted thoughts
    next_tick_at      TEXT,
    backoff_step      INTEGER NOT NULL DEFAULT 0,
    updated_at        TEXT    NOT NULL
);


CREATE TABLE IF NOT EXISTS usage_log (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    stream            TEXT    NOT NULL,
    model             TEXT    NOT NULL,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms        INTEGER,
    created_at        TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_created ON usage_log(created_at);
