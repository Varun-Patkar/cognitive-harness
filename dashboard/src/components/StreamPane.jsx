import { useEffect, useRef } from 'react';
import { STREAM_LABELS } from '../api';
import { TokenMeter } from './TokenMeter';

const time = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour12: false }) : '');

/** One stream's live output. Everything the stream produces is shown, including the
 *  dull outcomes, because "nothing came of it" is a real and frequent result. */
export function StreamPane({ stream, events, state, paused, onTogglePause, onInspect }) {
  const scroller = useRef(null);
  const pinned = useRef(true);

  useEffect(() => {
    const node = scroller.current;
    if (node && pinned.current) node.scrollTop = node.scrollHeight;
  }, [events]);

  const onScroll = () => {
    const node = scroller.current;
    if (node) pinned.current = node.scrollHeight - node.scrollTop - node.clientHeight < 40;
  };

  return (
    <section className="panel">
      <header>
        <span>{STREAM_LABELS[stream] ?? stream}</span>
        <span className="spacer" />
        {state?.status && <span className="pill">{state.status}</span>}
        {state?.subsession_id != null && <span className="pill">sub {state.subsession_id}</span>}
        <button className={paused ? 'active' : ''} onClick={() => onTogglePause(stream, !paused)}>
          {paused ? 'resume' : 'pause'}
        </button>
      </header>

      <TokenMeter ledger={state?.ledger} label="window" />

      <div className="stream-events" ref={scroller} onScroll={onScroll}>
        {events.length === 0 && <div className="muted">no activity yet</div>}
        {events.map((event) => (
          <div key={event.id} className={`event t-${event.type}`}>
            <div className="meta">
              <span className="id" onClick={() => onInspect(event.id)}>#{event.id}</span>
              <span>{event.type}</span>
              <span>{time(event.created_at)}</span>
              {event.detail?.usage?.latency_ms != null && <span>{event.detail.usage.latency_ms}ms</span>}
            </div>
            <div className="text">{event.content}</div>
          </div>
        ))}
      </div>
    </section>
  );
}
