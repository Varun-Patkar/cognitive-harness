import { useEffect, useRef, useState } from 'react';

const time = (iso) => (iso ? new Date(iso).toLocaleString([], { hour12: false }) : '');

/** The conversation, plus anything the agent decided to volunteer while you were away. */
export function ChatPane({ messages, busy, onSend }) {
  const [draft, setDraft] = useState('');
  const scroller = useRef(null);

  useEffect(() => {
    const node = scroller.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [messages, busy]);

  const send = () => {
    const text = draft.trim();
    if (!text || busy) return;
    setDraft('');
    onSend(text);
  };

  return (
    <div className="chat">
      <div className="chat-log" ref={scroller}>
        {messages.map((message, index) => (
          <div key={message.key ?? index} className={`msg ${message.role}`}>
            {message.role === 'volunteered' && (
              <span className="tag">thought of this at {time(message.created_at)}</span>
            )}
            {message.content}
            {message.seam && <span className="seam">— {message.seam} —</span>}
          </div>
        ))}
        {busy && <div className="msg assistant muted">thinking…</div>}
      </div>

      <div className="composer">
        <textarea
          value={draft}
          placeholder="say something"
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey) {
              event.preventDefault();
              send();
            }
          }}
        />
        <button onClick={send} disabled={busy || !draft.trim()}>send</button>
      </div>
    </div>
  );
}
