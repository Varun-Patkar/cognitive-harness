import { useEffect, useRef, useState } from 'react';

/**
 * Read-only WebSocket mirror of every cognitive event.
 * Reconnects on its own so the observer never silently goes blind.
 */
export function useMirror({ onEvent, onChannel }) {
  const [connected, setConnected] = useState(false);
  const handlers = useRef({ onEvent, onChannel });
  handlers.current = { onEvent, onChannel };

  useEffect(() => {
    let socket;
    let retry;
    let closed = false;

    const connect = () => {
      const protocol = window.location.protocol === 'https:' ? 'wss' : 'ws';
      socket = new WebSocket(`${protocol}://${window.location.host}/ws/mirror`);

      socket.onopen = () => setConnected(true);
      socket.onclose = () => {
        setConnected(false);
        if (!closed) retry = setTimeout(connect, 2000);
      };
      socket.onerror = () => socket.close();
      socket.onmessage = (raw) => {
        let message;
        try {
          message = JSON.parse(raw.data);
        } catch {
          return;
        }
        if (message.channel === 'ping') return;
        if (message.channel === 'event') handlers.current.onEvent?.(message.payload);
        handlers.current.onChannel?.(message.channel, message.payload, message.at);
      };
    };

    connect();
    return () => {
      closed = true;
      clearTimeout(retry);
      socket?.close();
    };
  }, []);

  return connected;
}
