/** Thin wrapper over the harness REST API. All endpoints are observer-facing. */

async function request(path, options = {}) {
  const response = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!response.ok) {
    const body = await response.text();
    throw new Error(`${response.status}: ${body.slice(0, 300)}`);
  }
  return response.json();
}

export const api = {
  state: () => request('/api/state'),
  models: () => request('/api/models'),
  selectModel: (body) => request('/api/models/select', { method: 'POST', body: JSON.stringify(body) }),

  chat: (message) => request('/api/chat', { method: 'POST', body: JSON.stringify({ message }) }),
  chatHistory: (limit = 200) => request(`/api/chat/history?limit=${limit}`),
  pending: () => request('/api/pending'),

  events: (params = {}) => {
    const query = new URLSearchParams(
      Object.entries(params).filter(([, value]) => value !== undefined && value !== null),
    );
    return request(`/api/events?${query}`);
  },
  provenance: (id) => request(`/api/provenance/${id}`),
  streamHistory: (stream, limit = 200) => request(`/api/streams/${stream}/history?limit=${limit}`),
  subsessions: () => request('/api/subsessions'),
  digests: () => request('/api/digests'),
  memory: (limit = 100) => request(`/api/memory?limit=${limit}`),
  graph: (limit = 150) => request(`/api/graph?limit=${limit}`),
  notes: () => request('/api/notes'),
  selfModel: () => request('/api/self-model'),
  personModel: () => request('/api/person-model'),

  pause: () => request('/api/control/pause', { method: 'POST' }),
  resume: () => request('/api/control/resume', { method: 'POST' }),
  sleep: () => request('/api/control/sleep', { method: 'POST' }),
  pauseStream: (stream, paused) =>
    request('/api/control/stream', { method: 'POST', body: JSON.stringify({ stream, paused }) }),
  resetPhrase: () => request('/api/control/reset-phrase'),
  reset: (confirm) => request('/api/control/reset', { method: 'POST', body: JSON.stringify({ confirm }) }),
};

export const STREAMS = ['foreground', 'person', 'background', 'selfmodel', 'consolidation'];

export const STREAM_LABELS = {
  foreground: 'Foreground · conversation',
  person: 'Person model',
  background: 'Background · association',
  selfmodel: 'Self model',
  consolidation: 'Consolidation · dream',
  system: 'Harness',
};
