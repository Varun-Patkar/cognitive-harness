import { useEffect, useState } from 'react';
import { api } from '../api';

/** Walks an idea back to whatever seeded it, so a claim like "I thought of this earlier"
 *  can be checked against real provenance rather than taken on faith. */
export function ProvenanceViewer({ eventId, onClose }) {
  const [graph, setGraph] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (eventId == null) return;
    setGraph(null);
    setError(null);
    api.provenance(eventId).then(setGraph).catch((err) => setError(err.message));
  }, [eventId]);

  if (eventId == null) return null;

  const nodes = [...(graph?.nodes ?? [])].sort((a, b) => a.id - b.id);
  const incoming = new Map();
  for (const edge of graph?.edges ?? []) {
    if (!incoming.has(edge.to)) incoming.set(edge.to, []);
    incoming.get(edge.to).push(edge);
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="panel modal" onClick={(event) => event.stopPropagation()}>
        <header>
          Provenance of #{eventId}
          <span className="spacer" />
          <button onClick={onClose}>close</button>
        </header>
        <div className="content rowgap">
          {error && <div className="muted">{error}</div>}
          {!graph && !error && <div className="muted">tracing…</div>}
          {nodes.map((node) => (
            <div key={node.id} className={`event t-${node.type}`}>
              <div className="meta">
                <span className="id">#{node.id}</span>
                <span>{node.stream}/{node.type}</span>
                <span>{node.created_at}</span>
                {node.id === eventId && <span style={{ color: 'var(--accent)' }}>← the idea</span>}
              </div>
              <div className="text">{node.content}</div>
              <div className="meta">
                {(incoming.get(node.id) ?? []).map((edge, index) => (
                  <span key={index}>from #{edge.from} ({edge.kind})</span>
                ))}
              </div>
            </div>
          ))}
          {graph && nodes.length === 1 && (
            <div className="muted">
              This event has no antecedents — it originated here rather than being built on
              anything earlier.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
