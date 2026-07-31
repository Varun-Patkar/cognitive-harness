import { useEffect, useMemo, useState } from 'react';
import { api } from '../api';

const WIDTH = 1000;
const HEIGHT = 640;
const ITERATIONS = 320;

/**
 * Lays the graph out with a small force simulation, run to completion once per data
 * change rather than animated, so the picture is stable and cheap. Repulsion keeps
 * nodes apart, edges pull their endpoints together, and a weak centring force stops
 * disconnected components drifting off the canvas.
 */
function layout(nodes, edges) {
  const points = nodes.map((node, index) => {
    const angle = (index / Math.max(1, nodes.length)) * Math.PI * 2;
    return {
      ...node,
      x: WIDTH / 2 + Math.cos(angle) * (150 + (index % 7) * 22),
      y: HEIGHT / 2 + Math.sin(angle) * (150 + (index % 5) * 26),
      vx: 0,
      vy: 0,
    };
  });
  const index = new Map(points.map((point) => [point.id, point]));
  const links = edges
    .map((edge) => ({ ...edge, a: index.get(edge.from_id), b: index.get(edge.to_id) }))
    .filter((link) => link.a && link.b);

  for (let step = 0; step < ITERATIONS; step += 1) {
    const cooling = 1 - step / ITERATIONS;

    for (let i = 0; i < points.length; i += 1) {
      for (let j = i + 1; j < points.length; j += 1) {
        const a = points[i];
        const b = points[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let distance = Math.hypot(dx, dy) || 0.01;
        if (distance > 420) continue;
        const force = 9000 / (distance * distance);
        dx /= distance;
        dy /= distance;
        a.vx -= dx * force;
        a.vy -= dy * force;
        b.vx += dx * force;
        b.vy += dy * force;
      }
    }

    for (const link of links) {
      const dx = link.b.x - link.a.x;
      const dy = link.b.y - link.a.y;
      const distance = Math.hypot(dx, dy) || 0.01;
      const force = (distance - 140) * 0.02 * (0.4 + link.weight);
      const ux = (dx / distance) * force;
      const uy = (dy / distance) * force;
      link.a.vx += ux;
      link.a.vy += uy;
      link.b.vx -= ux;
      link.b.vy -= uy;
    }

    for (const point of points) {
      point.vx += (WIDTH / 2 - point.x) * 0.004;
      point.vy += (HEIGHT / 2 - point.y) * 0.004;
      point.x += Math.max(-20, Math.min(20, point.vx)) * cooling;
      point.y += Math.max(-20, Math.min(20, point.vy)) * cooling;
      point.vx *= 0.82;
      point.vy *= 0.82;
      point.x = Math.max(40, Math.min(WIDTH - 40, point.x));
      point.y = Math.max(28, Math.min(HEIGHT - 28, point.y));
    }
  }
  return { points, links };
}

const KIND_COLOUR = {
  person: '#6ea8fe',
  question: '#e0a33e',
  feeling: '#c98fe0',
  artifact: '#5fbf7f',
  concept: '#8b93a3',
};

/** The concept graph: what the agent has named, and how it says those things connect. */
export function GraphView() {
  const [data, setData] = useState({ nodes: [], edges: [], stats: {} });
  const [hovered, setHovered] = useState(null);

  useEffect(() => {
    const load = () => api.graph().then(setData).catch(() => {});
    load();
    const timer = setInterval(load, 8000);
    return () => clearInterval(timer);
  }, []);

  const { points, links } = useMemo(
    () => layout(data.nodes ?? [], data.edges ?? []),
    [data.nodes, data.edges],
  );

  const neighbours = useMemo(() => {
    if (hovered == null) return null;
    const set = new Set([hovered]);
    for (const link of links) {
      if (link.from_id === hovered) set.add(link.to_id);
      if (link.to_id === hovered) set.add(link.from_id);
    }
    return set;
  }, [hovered, links]);

  const dim = (id) => neighbours != null && !neighbours.has(id);

  return (
    <section className="panel graph-panel">
      <header>
        <span>Concept graph</span>
        <span className="spacer" />
        <span className="pill">{data.stats?.concepts ?? points.length} nodes</span>
        <span className="pill">{data.stats?.edges ?? links.length} edges</span>
      </header>
      <div className="graph-canvas">
        {points.length === 0 ? (
          <div className="muted" style={{ padding: 14 }}>
            Nothing named yet. Concepts appear as the agent thinks.
          </div>
        ) : (
          <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} preserveAspectRatio="xMidYMid meet">
            {links.map((link) => (
              <g key={link.id} opacity={dim(link.from_id) && dim(link.to_id) ? 0.12 : 0.75}>
                <line
                  x1={link.a.x}
                  y1={link.a.y}
                  x2={link.b.x}
                  y2={link.b.y}
                  stroke="#39404d"
                  strokeWidth={0.6 + link.weight * 2}
                />
                {neighbours?.has(link.from_id) || neighbours?.has(link.to_id) ? (
                  <text
                    className="edge-label"
                    x={(link.a.x + link.b.x) / 2}
                    y={(link.a.y + link.b.y) / 2 - 3}
                    textAnchor="middle"
                  >
                    {link.relation}
                  </text>
                ) : null}
              </g>
            ))}
            {points.map((point) => (
              <g
                key={point.id}
                opacity={dim(point.id) ? 0.2 : 1}
                onMouseEnter={() => setHovered(point.id)}
                onMouseLeave={() => setHovered(null)}
              >
                <circle
                  cx={point.x}
                  cy={point.y}
                  r={5 + Math.min(9, point.mentions) + point.activation * 4}
                  fill={KIND_COLOUR[point.kind] ?? KIND_COLOUR.concept}
                  fillOpacity={0.25 + point.activation * 0.55}
                  stroke={KIND_COLOUR[point.kind] ?? KIND_COLOUR.concept}
                />
                <text className="node-label" x={point.x} y={point.y - 14} textAnchor="middle">
                  {point.label}
                </text>
              </g>
            ))}
          </svg>
        )}
      </div>
    </section>
  );
}
