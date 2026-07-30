import { useEffect, useState } from 'react';
import { api } from '../api';

/** Operator controls. Nothing here is reachable by the agent. */
export function ControlBar({ state, connected, onChanged }) {
  const [models, setModels] = useState([]);
  const [phrase, setPhrase] = useState('');
  const [confirm, setConfirm] = useState('');
  const [resetting, setResetting] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.models().then((data) => setModels(data.available ?? [])).catch(() => {});
    api.resetPhrase().then((data) => setPhrase(data.phrase)).catch(() => {});
  }, []);

  const harness = state?.harness ?? {};
  const modelState = state?.models ?? {};
  const paused = harness.global_paused;
  const llms = models.filter((model) => model.kind === 'llm');
  const embeds = models.filter((model) => model.kind === 'embedding');

  const act = async (fn) => {
    setBusy(true);
    try {
      await fn();
      await onChanged();
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <div className="topbar">
        <span className="brand">Cognitive Harness</span>
        <span className={`pill ${paused ? 'paused' : harness.lifecycle_mode}`}>
          {paused ? 'PAUSED' : harness.lifecycle_mode ?? '—'}
        </span>
        <span className="pill">gen {harness.generation ?? '—'}</span>
        <span className="pill">{connected ? 'mirror live' : 'mirror offline'}</span>
        <span className="pill">
          {(state?.tokens_this_hour ?? 0).toLocaleString()} / {(state?.token_ceiling_per_hour ?? 0).toLocaleString()} tok/h
        </span>
        {harness.recovered_from_crash && <span className="pill paused">recovered from crash</span>}

        <span className="spacer" />

        <select
          value={modelState.chat ?? ''}
          disabled={busy}
          onChange={(event) => act(() => api.selectModel({ chat_model: event.target.value }))}
        >
          {llms.map((model) => (
            <option key={model.key} value={model.key}>
              {model.display_name}
              {model.loaded ? ' ·loaded' : ''}
            </option>
          ))}
        </select>

        <select
          value={modelState.embed ?? ''}
          disabled={busy}
          onChange={(event) => act(() => api.selectModel({ embed_model: event.target.value }))}
        >
          {embeds.map((model) => (
            <option key={model.key} value={model.key}>
              {model.display_name}
              {model.quantization ? ` ·${model.quantization}` : ''}
            </option>
          ))}
        </select>

        <span className="pill">ctx {modelState.context_length ?? '—'}</span>

        <button onClick={() => act(api.sleep)} disabled={busy}>sleep now</button>
        <button
          className={paused ? 'active' : 'danger'}
          disabled={busy}
          onClick={() => act(paused ? api.resume : api.pause)}
        >
          {paused ? 'resume cognition' : 'PAUSE ALL COGNITION'}
        </button>
        <button className="danger" onClick={() => setResetting(true)}>reset</button>
      </div>

      {resetting && (
        <div className="modal-backdrop" onClick={() => setResetting(false)}>
          <div className="panel modal" onClick={(event) => event.stopPropagation()}>
            <header>Erase this agent</header>
            <div className="content rowgap">
              <p>
                This deletes every memory, thought, note, digest, and both models. The agent
                restarts as a blank that knows only its own architecture. The current database is
                archived first, so this generation is recoverable as a file — but the running agent
                will not remember any of it.
              </p>
              <p className="muted">
                Type <span className="mono">{phrase}</span> to confirm.
              </p>
              <input value={confirm} onChange={(event) => setConfirm(event.target.value)} />
              <div style={{ display: 'flex', gap: 8 }}>
                <button onClick={() => setResetting(false)}>cancel</button>
                <button
                  className="danger"
                  disabled={confirm !== phrase || busy}
                  onClick={() =>
                    act(async () => {
                      await api.reset(confirm);
                      setResetting(false);
                      setConfirm('');
                    })
                  }
                >
                  erase everything
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
