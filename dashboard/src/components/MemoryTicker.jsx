import { useEffect, useRef } from 'react';

const time = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour12: false }) : '');

/** Non-event channels: memory writes, compression, rollover, truncation, lifecycle. */
export function MemoryTicker({ entries }) {
  const scroller = useRef(null);

  useEffect(() => {
    const node = scroller.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [entries]);

  return (
    <section className="panel">
      <header>Harness activity</header>
      <div className="ticker" ref={scroller}>
        {entries.length === 0 && <div>quiet</div>}
        {entries.map((entry, index) => (
          <div key={index}>
            {time(entry.at)} · {entry.channel} · {entry.summary}
          </div>
        ))}
      </div>
    </section>
  );
}
