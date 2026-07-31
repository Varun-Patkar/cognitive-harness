import { useCallback, useEffect, useState } from 'react';
import { api } from '../api';

/** Everything the agent holds that is not a live stream: its two models, its memory,
 *  its scratchpad, and the digests it is carrying forward. */
export function InspectorTab({ tab }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    const loaders = {
      self: api.selfModel,
      person: api.personModel,
      memory: () => api.memory(150),
      notes: api.notes,
      digests: api.digests,
      subsessions: api.subsessions,
    };
    try {
      // Tag the payload so a response arriving after a tab switch is discarded rather
      // than rendered by the wrong branch.
      setData({ tab, payload: await loaders[tab]() });
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }, [tab]);

  useEffect(() => {
    setData(null);
    setError(null);
    load();
    const timer = setInterval(load, 6000);
    return () => clearInterval(timer);
  }, [load]);

  if (error) return <div className="scroll muted">{error}</div>;
  if (!data || data.tab !== tab) return <div className="scroll muted">loading…</div>;
  const payload = data.payload;

  if (tab === 'self' || tab === 'person') {
    return (
      <div className="scroll rowgap">
        <section className="panel">
          <header>Current</header>
          <div style={{ padding: 12 }}>
            <pre className="json">{JSON.stringify(payload.current ?? {}, null, 2)}</pre>
          </div>
        </section>
        <section className="panel">
          <header>Revisions ({payload.history?.length ?? 0})</header>
          <div style={{ padding: 12 }} className="rowgap">
            {(payload.history ?? []).map((entry) => (
              <div key={entry.id} className="event">
                <div className="meta">
                  <span>v{entry.version}</span>
                  <span>{entry.created_at}</span>
                </div>
                <div className="text">{entry.reason}</div>
              </div>
            ))}
          </div>
        </section>
      </div>
    );
  }

  if (tab === 'memory') {
    const stats = payload.stats ?? {};
    return (
      <div className="scroll rowgap">
        <div className="mono muted">
          {stats.memories ?? 0} memories · {stats.concepts ?? 0} concepts · {stats.edges ?? 0} edges ·
          mean activation {stats.mean_activation ?? 0}
        </div>
        {(payload.memories ?? []).length === 0 && <div className="muted">nothing remembered yet</div>}
        {(payload.memories ?? []).map((memory) => (
          <div key={memory.id} className="event">
            <div className="meta">
              <span className="id">#{memory.id}</span>
              <span>{memory.kind}</span>
              <span>act {Number(memory.activation).toFixed(2)}</span>
              <span>imp {Number(memory.importance).toFixed(2)}</span>
              <span>recalled {memory.times_activated}×</span>
            </div>
            <div className="text">{memory.content}</div>
          </div>
        ))}
      </div>
    );
  }

  if (tab === 'notes') {
    return (
      <div className="scroll rowgap">
        {(payload.notes ?? []).length === 0 && <div className="muted">the scratchpad is empty</div>}
        {(payload.notes ?? []).map((note) => (
          <section key={note.id} className="panel">
            <header>{note.title}<span className="spacer" /><span className="mono">{note.updated_at}</span></header>
            <div style={{ padding: 12 }}>
              <pre className="json">{note.content}</pre>
            </div>
          </section>
        ))}
      </div>
    );
  }

  if (tab === 'digests') {
    return (
      <div className="scroll rowgap">
        {(payload.digests ?? []).length === 0 && <div className="muted">nothing compressed yet</div>}
        {(payload.digests ?? []).map((digest) => (
          <section key={digest.id} className="panel">
            <header>
              {digest.stream} · {digest.kind} · covers messages {digest.covers_from}–{digest.covers_to}
              <span className="spacer" />
              <span className="mono">{digest.created_at}</span>
            </header>
            <div style={{ padding: 12 }}>
              <pre className="json">{JSON.stringify(digest.content, null, 2)}</pre>
            </div>
          </section>
        ))}
      </div>
    );
  }

  return (
    <div className="scroll rowgap">
      {(payload.subsessions ?? []).map((sub) => (
        <div key={sub.id} className="event">
          <div className="meta">
            <span className="id">#{sub.id}</span>
            <span>{sub.stream} seq {sub.seq}</span>
            <span>{sub.opened_at}</span>
            <span>{sub.closed_at ? `closed: ${sub.close_reason}` : 'open'}</span>
          </div>
        </div>
      ))}
    </div>
  );
}
