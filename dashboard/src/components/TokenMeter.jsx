/** Context fill for one stream. The bar tracks the reclaimable window, since that is what
 *  compression and rollover act on; the fixed system-prompt overhead is shown separately. */
export function TokenMeter({ ledger, label }) {
  if (!ledger) return null;
  const pct = Math.min(100, (ledger.fraction ?? 0) * 100);
  const level = pct >= ledger.rollover_at * 100 ? 'hot' : pct >= ledger.compress_at * 100 ? 'warn' : '';

  return (
    <div className="meter">
      <div className="labels">
        <span>
          {label ?? 'window'}
          {ledger.starved && <span style={{ color: 'var(--danger)' }}> · starved</span>}
        </span>
        <span>
          {ledger.window?.toLocaleString()} / {ledger.reclaimable?.toLocaleString()} ({pct.toFixed(1)}%)
          <span className="muted"> · +{ledger.overhead?.toLocaleString()} fixed</span>
        </span>
      </div>
      <div className="track">
        <div className={`fill ${level}`} style={{ width: `${pct}%` }} />
        <div className="mark" style={{ left: `${ledger.compress_at * 100}%` }} title="compression" />
        <div className="mark" style={{ left: `${ledger.rollover_at * 100}%` }} title="rollover" />
      </div>
    </div>
  );
}
