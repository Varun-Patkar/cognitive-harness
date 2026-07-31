import { useCallback, useEffect, useMemo, useState } from 'react';
import { api, STREAMS } from './api';
import { useMirror } from './useMirror';
import { ChatPane } from './components/ChatPane';
import { ControlBar } from './components/ControlBar';
import { GraphView } from './components/GraphView';
import { InspectorTab } from './components/InspectorTab';
import { MemoryTicker } from './components/MemoryTicker';
import { ProvenanceViewer } from './components/ProvenanceViewer';
import { StreamPane } from './components/StreamPane';

const TABS = [
  ['streams', 'Streams'],
  ['graph', 'Graph'],
  ['self', 'Self model'],
  ['person', 'Person model'],
  ['memory', 'Memory'],
  ['notes', 'Scratchpad'],
  ['digests', 'Digests'],
  ['subsessions', 'Subsessions'],
];

const EVENT_CAP = 400;

function summarise(channel, payload) {
  switch (channel) {
    case 'compression':
      return `${payload.stream}: folded ${payload.compressed} messages into digest ${payload.digest_id}`;
    case 'rollover':
      return `${payload.stream}: subsession ${payload.closed_subsession} → ${payload.new_subsession}`;
    case 'truncated':
      return `${payload.stream}: hit the token cap (${payload.recovered ? 'salvaged' : 'lost'})`;
    case 'lifecycle':
      return `mode → ${payload.mode}`;
    case 'idle_cycle':
      return `idle pass (${payload.mode}): ${Object.keys(payload.ran ?? {}).join(', ') || 'nothing ran'}`;
    case 'queued_message':
      return 'the agent queued something to tell you';
    case 'parse_failure':
      return `${payload.stream}: output did not parse`;
    case 'self_model':
      return `self model → v${payload.version}`;
    case 'person_model':
      return `person model → v${payload.version}`;
    case 'reset':
      return `erased; generation ${payload.generation}`;
    case 'wake':
      return `woke after ${payload.elapsed}`;
    default:
      return '';
  }
}

export default function App() {
  const [state, setState] = useState(null);
  const [events, setEvents] = useState([]);
  const [ticker, setTicker] = useState([]);
  const [messages, setMessages] = useState([]);
  const [busy, setBusy] = useState(false);
  const [tab, setTab] = useState('streams');
  const [inspecting, setInspecting] = useState(null);

  const refreshState = useCallback(async () => {
    try {
      setState(await api.state());
    } catch {
      setState(null);
    }
  }, []);

  useEffect(() => {
    refreshState();
    const timer = setInterval(refreshState, 4000);
    return () => clearInterval(timer);
  }, [refreshState]);

  useEffect(() => {
    api.events({ limit: EVENT_CAP }).then((data) => setEvents(data.events ?? [])).catch(() => {});
    api.chatHistory().then((data) => {
      const restored = (data.messages ?? [])
        .filter((message) => message.role === 'user' || message.role === 'assistant')
        .map((message) => ({
          key: `m${message.id}`,
          role: message.role,
          content: message.content,
          created_at: message.created_at,
        }));
      setMessages(restored);
    }).catch(() => {});
    api.pending().then((data) => {
      const queued = (data.pending ?? []).map((item) => ({
        key: `p${item.id}`,
        role: 'volunteered',
        content: item.content,
        created_at: item.created_at,
      }));
      if (queued.length) setMessages((prev) => [...prev, ...queued]);
    }).catch(() => {});
  }, []);

  const connected = useMirror({
    onEvent: (event) =>
      setEvents((prev) => (prev.some((e) => e.id === event.id) ? prev : [...prev, event].slice(-EVENT_CAP))),
    onChannel: (channel, payload, at) => {
      const summary = summarise(channel, payload);
      if (summary) setTicker((prev) => [...prev, { channel, summary, at }].slice(-200));
      if (['rollover', 'compression', 'lifecycle', 'reset', 'self_model', 'person_model'].includes(channel)) {
        refreshState();
      }
      if (channel === 'reset') {
        setEvents([]);
        setMessages([]);
      }
    },
  });

  const byStream = useMemo(() => {
    const grouped = Object.fromEntries(STREAMS.map((stream) => [stream, []]));
    for (const event of events) {
      if (grouped[event.stream]) grouped[event.stream].push(event);
    }
    return grouped;
  }, [events]);

  const send = async (text) => {
    setMessages((prev) => [...prev, { key: `u${Date.now()}`, role: 'user', content: text }]);
    setBusy(true);
    try {
      const result = await api.chat(text);
      const volunteered = (result.volunteered ?? []).map((item) => ({
        key: `p${item.id}`,
        role: 'volunteered',
        content: item.content,
        created_at: item.created_at,
      }));
      setMessages((prev) => [
        ...prev,
        ...volunteered,
        { key: `a${result.event_id}`, role: 'assistant', content: result.reply },
      ]);
    } catch (error) {
      setMessages((prev) => [...prev, { key: `e${Date.now()}`, role: 'assistant', content: `[harness error] ${error.message}` }]);
    } finally {
      setBusy(false);
      refreshState();
    }
  };

  const togglePause = async (stream, paused) => {
    await api.pauseStream(stream, paused);
    refreshState();
  };

  const pausedStreams = new Set(state?.harness?.paused_streams ?? []);

  return (
    <div className="app">
      <ControlBar state={state} connected={connected} onChanged={refreshState} />

      <div className="body">
        <div className="left">
          <ChatPane messages={messages} busy={busy} onSend={send} />
          <MemoryTicker entries={ticker} />
        </div>

        <div className="right">
          <div className="tabs">
            {TABS.map(([key, label]) => (
              <button key={key} className={tab === key ? 'active' : ''} onClick={() => setTab(key)}>
                {label}
              </button>
            ))}
          </div>

          {tab === 'streams' ? (
            <div className="streams">
              {STREAMS.map((stream) => (
                <StreamPane
                  key={stream}
                  stream={stream}
                  events={byStream[stream]}
                  state={state?.streams?.[stream]}
                  paused={pausedStreams.has(stream)}
                  onTogglePause={togglePause}
                  onInspect={setInspecting}
                />
              ))}
            </div>
          ) : tab === 'graph' ? (
            <div className="graph-tab">
              <GraphView />
            </div>
          ) : (
            <InspectorTab tab={tab} />
          )}
        </div>
      </div>

      <ProvenanceViewer eventId={inspecting} onClose={() => setInspecting(null)} />
    </div>
  );
}
