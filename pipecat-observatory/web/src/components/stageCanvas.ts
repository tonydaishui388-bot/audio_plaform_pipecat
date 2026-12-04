import type {
  EventEnvelope,
  FrameCategory,
  FrameDirection,
  FrameHop,
  FrameShape,
  TopologyEdge,
} from "../types/protocol";
import { TRACK_GAP } from "./geometry";
import type { PlacedNode } from "./stageLayout";
import { isCategoryVisible } from "./categories";
import type { ObservatoryFilter, TaxonomyDocument } from "../types/protocol";

export interface Particle {
  frameId: number | null;
  category: FrameCategory;
  shape: FrameShape;
  direction: FrameDirection;
  firstPush: boolean;
  interim: boolean;
  textMark: boolean;
  rms: number;
  sourceId: string;
  destId: string;
  progress: number;
}

export interface DrawnParticle {
  frameId: number | null;
  x: number;
  y: number;
}

interface Point {
  x: number;
  y: number;
}

interface Geom {
  sourceId: string;
  destId: string;
  direction: FrameDirection;
  start: Point;
  c1: Point;
  c2: Point;
  end: Point;
  length: number;
}

export interface StagePalette {
  down: string;
  up: string;
  danger: string;
  text: string;
  canvas: string;
  categories: Record<FrameCategory, string>;
  shapes: Record<FrameCategory, FrameShape>;
}

const TRAVEL_MS = 900;
const PARTICLE_CAP = 400;

function pair(source: string, dest: string): string {
  return `${source}\u0000${dest}`;
}

function cubic(geom: Geom, t: number): Point {
  const u = 1 - t;
  const uu = u * u;
  const tt = t * t;
  return {
    x: uu * u * geom.start.x + 3 * uu * t * geom.c1.x + 3 * u * tt * geom.c2.x + tt * t * geom.end.x,
    y: uu * u * geom.start.y + 3 * uu * t * geom.c1.y + 3 * u * tt * geom.c2.y + tt * t * geom.end.y,
  };
}

function cubicTangent(geom: Geom, t: number): Point {
  const u = 1 - t;
  return {
    x: 3 * u * u * (geom.c1.x - geom.start.x) + 6 * u * t * (geom.c2.x - geom.c1.x) + 3 * t * t * (geom.end.x - geom.c2.x),
    y: 3 * u * u * (geom.c1.y - geom.start.y) + 6 * u * t * (geom.c2.y - geom.c1.y) + 3 * t * t * (geom.end.y - geom.c2.y),
  };
}

function buildGeoms(nodes: PlacedNode[], edges: TopologyEdge[]): Map<string, Geom> {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const geoms = new Map<string, Geom>();
  for (const edge of edges) {
    const source = byId.get(edge.source_id);
    const dest = byId.get(edge.target_id);
    if (!source || !dest) continue;
    const forward = dest.x + dest.w * 0.5 >= source.x + source.w * 0.5;
    const start = {
      x: forward ? source.x + source.w : source.x,
      y: source.y + source.cardH / 2,
    };
    const end = {
      x: forward ? dest.x : dest.x + dest.w,
      y: dest.y + dest.cardH / 2,
    };
    const dx = end.x - start.x;
    const dy = end.y - start.y;
    const len = Math.hypot(dx, dy) || 1;
    const nx = -dy / len;
    const ny = dx / len;
    const bend = Math.min(80, Math.abs(dx) * 0.45 + 24);
    const sign = dx >= 0 ? 1 : -1;
    for (const direction of ["downstream", "upstream"] as const) {
      const off = direction === "downstream" ? -TRACK_GAP / 2 : TRACK_GAP / 2;
      const startO = { x: start.x + nx * off, y: start.y + ny * off };
      const endO = { x: end.x + nx * off, y: end.y + ny * off };
      const geom: Geom = {
        sourceId: edge.source_id,
        destId: edge.target_id,
        direction,
        start: startO,
        c1: { x: startO.x + sign * bend, y: startO.y },
        c2: { x: endO.x - sign * bend, y: endO.y },
        end: endO,
        length: len,
      };
      geoms.set(`${pair(edge.source_id, edge.target_id)}\u0000${direction}`, geom);
    }
  }
  return geoms;
}

function resolveEdge(
  source: string,
  dest: string,
  edges: TopologyEdge[],
  hidden: ReadonlySet<string>,
): { sourceId: string; destId: string } | null {
  const direct = edges.find((edge) => edge.source_id === source && edge.target_id === dest);
  if (direct) return { sourceId: direct.source_id, destId: direct.target_id };
  const reverse = edges.find((edge) => edge.source_id === dest && edge.target_id === source);
  if (reverse) return { sourceId: reverse.source_id, destId: reverse.target_id };
  if (!hidden.has(source) && hidden.has(dest)) {
    const found = edges.find((edge) => edge.source_id === source);
    if (found) return { sourceId: found.source_id, destId: found.target_id };
  }
  if (hidden.has(source) && !hidden.has(dest)) {
    const found = edges.find((edge) => edge.target_id === dest);
    if (found) return { sourceId: found.source_id, destId: found.target_id };
  }
  return null;
}

function lowerBound(events: EventEnvelope[], mono: number): number {
  let lo = 0;
  let hi = events.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    const event = events[mid];
    if (!event || event.mono_ms < mono) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function capParticles(particles: Particle[]): Particle[] {
  if (particles.length <= PARTICLE_CAP) return particles;
  const control = particles.filter((particle) => particle.category === "control");
  const audio = particles.filter(
    (particle) => particle.category === "audio_in" || particle.category === "tts" || particle.category === "metrics",
  );
  const rest = particles.filter(
    (particle) =>
      particle.category !== "control" &&
      particle.category !== "audio_in" &&
      particle.category !== "tts" &&
      particle.category !== "metrics",
  );
  const room = Math.max(0, PARTICLE_CAP - control.length);
  const keptRest = rest.slice(Math.max(0, rest.length - room));
  const audioRoom = Math.max(0, room - keptRest.length);
  const keptAudio = audio.slice(Math.max(0, audio.length - audioRoom));
  return [...keptAudio, ...keptRest, ...control];
}

export function collectParticles(input: {
  events: EventEnvelope[];
  edges: TopologyEdge[];
  hiddenIds: readonly string[];
  cursorMs: number;
  filter: ObservatoryFilter;
  taxonomy: TaxonomyDocument | null;
  shapes: Record<FrameCategory, FrameShape>;
  hops: FrameHop[];
  selectedFrameId: number | null;
  nodeId: string | null;
}): Particle[] {
  const hidden = new Set(input.hiddenIds);
  const query = input.filter.query.trim().toLowerCase();
  const particles: Particle[] = [];
  const start = lowerBound(input.events, input.cursorMs - TRAVEL_MS);
  for (let index = start; index < input.events.length; index += 1) {
    const event = input.events[index];
    if (!event) continue;
    if (event.mono_ms > input.cursorMs) break;
    if (event.type !== "frame.event" && event.type !== "frame.batch") continue;
    const payload = event.payload;
    if (!isCategoryVisible(input.filter, input.taxonomy, payload.category)) continue;
    if (input.filter.direction && payload.direction !== input.filter.direction) continue;
    if (input.filter.first_push_only && !payload.first_push) continue;
    if (input.nodeId && payload.source_id !== input.nodeId && payload.dest_id !== input.nodeId) continue;
    const progress = (input.cursorMs - event.mono_ms) / TRAVEL_MS;
    if (progress < 0 || progress > 1) continue;
    const resolved = resolveEdge(payload.source_id, payload.dest_id, input.edges, hidden);
    if (!resolved) continue;
    const interim = event.type === "frame.event" && event.payload.frame_class.toLowerCase().includes("interim");
    const textMark = event.type === "frame.event" && event.payload.frame_class.toLowerCase().includes("text");
    const summary = event.type === "frame.event" ? event.payload.summary : event.payload.frame_class;
    if (query && !`${summary} ${payload.source_id} ${payload.dest_id}`.toLowerCase().includes(query)) continue;
    const frameId = event.type === "frame.event" ? event.payload.frame_id : (event.payload.sample_frame_ids[0] ?? null);
    particles.push({
      frameId,
      category: payload.category,
      shape: input.shapes[payload.category],
      direction: payload.direction,
      firstPush: payload.first_push,
      interim,
      textMark,
      rms: event.type === "frame.batch" ? event.payload.rms : 0.45,
      sourceId: resolved.sourceId,
      destId: resolved.destId,
      progress,
    });
  }
  const capped = capParticles(particles);
  if (input.selectedFrameId == null) return capped;
  const present = new Set(capped.map((particle) => particle.frameId));
  for (const hop of input.hops) {
    if (present.has(input.selectedFrameId)) break;
    const resolved = resolveEdge(hop.source_id, hop.dest_id, input.edges, hidden);
    if (!resolved) continue;
    capped.push({
      frameId: input.selectedFrameId,
      category: "custom",
      shape: input.shapes.custom,
      direction: hop.direction,
      firstPush: hop.first_push,
      interim: false,
      textMark: false,
      rms: 0.4,
      sourceId: resolved.sourceId,
      destId: resolved.destId,
      progress: 0.55,
    });
    present.add(input.selectedFrameId);
  }
  return capped;
}

function roundRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number): void {
  const radius = Math.max(0, Math.min(r, w / 2, h / 2));
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.arcTo(x + w, y, x + w, y + h, radius);
  ctx.arcTo(x + w, y + h, x, y + h, radius);
  ctx.arcTo(x, y + h, x, y, radius);
  ctx.arcTo(x, y, x + w, y, radius);
  ctx.closePath();
}

function drawArrow(ctx: CanvasRenderingContext2D, x: number, y: number, angle: number, color: string, scale: number): void {
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(angle);
  ctx.scale(scale, scale);
  ctx.shadowBlur = 0;
  ctx.beginPath();
  ctx.moveTo(4.5, 0);
  ctx.lineTo(-3.2, 2.1);
  ctx.lineTo(-3.2, -2.1);
  ctx.closePath();
  ctx.fillStyle = color;
  ctx.fill();
  ctx.restore();
}

function paintShape(
  ctx: CanvasRenderingContext2D,
  particle: Particle,
  x: number,
  y: number,
  angle: number,
  color: string,
  alpha: number,
): void {
  const scale = particle.firstPush ? 1.3 : 0.85;
  ctx.save();
  ctx.globalAlpha = alpha * (particle.firstPush ? 1 : 0.72);
  ctx.fillStyle = color;
  ctx.strokeStyle = color;
  ctx.lineWidth = 1.25;
  if (particle.firstPush) {
    ctx.shadowColor = color;
    ctx.shadowBlur = 6;
  }
  ctx.translate(x, y);
  ctx.rotate(angle);
  if (particle.shape === "ribbon") {
    const thick = Math.max(2, Math.min(8, 2 + Math.max(0, Math.min(1, particle.rms)) * 6));
    roundRect(ctx, -14 * scale, -thick / 2, 28 * scale, thick, thick / 2);
    ctx.fill();
  } else if (particle.shape === "diamond") {
    const s = 5 * scale;
    ctx.beginPath();
    ctx.moveTo(0, -s);
    ctx.lineTo(s, 0);
    ctx.lineTo(0, s);
    ctx.lineTo(-s, 0);
    ctx.closePath();
    ctx.fill();
  } else if (particle.shape === "pill") {
    roundRect(ctx, -9 * scale, -4 * scale, 18 * scale, 8 * scale, 4 * scale);
    if (particle.interim) ctx.stroke();
    else ctx.fill();
  } else if (particle.shape === "comet") {
    ctx.beginPath();
    ctx.arc(0, 0, 2.4 * scale, 0, Math.PI * 2);
    ctx.fill();
  } else if (particle.shape === "beam") {
    ctx.lineWidth = 3.5 * scale;
    ctx.beginPath();
    ctx.moveTo(-12 * scale, 0);
    ctx.lineTo(12 * scale, 0);
    ctx.stroke();
    if (particle.textMark) {
      ctx.shadowBlur = 0;
      ctx.beginPath();
      ctx.arc(0, -6 * scale, 1.6 * scale, 0, Math.PI * 2);
      ctx.fill();
    }
  } else if (particle.shape === "shockwave") {
    const pulse = (particle.progress * 5) % 1;
    ctx.shadowBlur = 0;
    ctx.beginPath();
    ctx.arc(0, 0, (4 + pulse * 9) * scale, 0, Math.PI * 2);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(0, 0, 1.8 * scale, 0, Math.PI * 2);
    ctx.fill();
  } else if (particle.shape === "hex") {
    const radius = 6 * scale;
    ctx.beginPath();
    for (let step = 0; step < 6; step += 1) {
      const theta = (Math.PI / 3) * step - Math.PI / 6;
      const px = Math.cos(theta) * radius;
      const py = Math.sin(theta) * radius;
      if (step === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    }
    ctx.closePath();
    ctx.fill();
  } else {
    ctx.beginPath();
    ctx.arc(0, 0, 1.5 * scale, 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.restore();
}

export function drawStage(
  ctx: CanvasRenderingContext2D,
  input: {
    width: number;
    height: number;
    dpr: number;
    viewX: number;
    viewY: number;
    viewK: number;
    nodes: PlacedNode[];
    edges: TopologyEdge[];
    particles: Particle[];
    hops: FrameHop[];
    hiddenIds: readonly string[];
    selectedFrameId: number | null;
    palette: StagePalette;
  },
): DrawnParticle[] {
  const { width, height, dpr } = input;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.setTransform(dpr * input.viewK, 0, 0, dpr * input.viewK, dpr * input.viewX, dpr * input.viewY);
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.shadowBlur = 0;
  const unit = 1 / Math.max(input.viewK, 0.35);
  const geoms = buildGeoms(input.nodes, input.edges);
  const hidden = new Set(input.hiddenIds);
  const focusing = input.selectedFrameId != null;
  const hotEdges = new Set<string>();
  if (focusing) {
    for (const hop of input.hops) {
      const resolved = resolveEdge(hop.source_id, hop.dest_id, input.edges, hidden);
      if (!resolved) continue;
      hotEdges.add(pair(resolved.sourceId, resolved.destId));
    }
  }
  const upstreamHot = new Set<string>();
  for (const particle of input.particles) {
    if (particle.category === "control" && particle.direction === "upstream") {
      upstreamHot.add(pair(particle.sourceId, particle.destId));
    }
  }
  for (const geom of geoms.values()) {
    const key = pair(geom.sourceId, geom.destId);
    const hot = !focusing || hotEdges.has(key);
    const alert = geom.direction === "upstream" && upstreamHot.has(key);
    ctx.save();
    ctx.globalAlpha = hot ? 1 : 0.22;
    ctx.shadowBlur = 0;
    ctx.beginPath();
    ctx.moveTo(geom.start.x, geom.start.y);
    ctx.bezierCurveTo(geom.c1.x, geom.c1.y, geom.c2.x, geom.c2.y, geom.end.x, geom.end.y);
    if (alert) {
      ctx.setLineDash([]);
      ctx.strokeStyle = input.palette.danger;
      ctx.shadowColor = input.palette.danger;
      ctx.shadowBlur = 6 * unit;
      ctx.lineWidth = 1.7 * unit;
    } else if (geom.direction === "upstream") {
      ctx.setLineDash([5.5 * unit, 3.5 * unit]);
      ctx.strokeStyle = input.palette.up;
      ctx.lineWidth = 1.15 * unit;
    } else {
      ctx.setLineDash([]);
      ctx.strokeStyle = input.palette.down;
      ctx.lineWidth = 1.4 * unit;
    }
    ctx.stroke();
    ctx.shadowBlur = 0;
    ctx.setLineDash([]);
    const live = input.particles.some(
      (particle) => pair(particle.sourceId, particle.destId) === key,
    );
    if (alert || live) {
      const markerT = geom.direction === "downstream" ? 0.72 : 0.35;
      const marker = cubic(geom, markerT);
      const tangent = cubicTangent(geom, markerT);
      const angle = Math.atan2(tangent.y, tangent.x) + (geom.direction === "upstream" ? Math.PI : 0);
      const arrowColor = alert ? input.palette.danger : geom.direction === "downstream" ? input.palette.down : input.palette.up;
      drawArrow(ctx, marker.x, marker.y, angle, arrowColor, unit);
    }
    ctx.restore();
  }
  ctx.setLineDash([]);
  ctx.shadowBlur = 0;
  if (focusing) {
    ctx.font = `500 ${(10 * unit).toFixed(2)}px "JetBrains Mono", ui-monospace, monospace`;
    ctx.textAlign = "center";
    ctx.textBaseline = "bottom";
    ctx.lineJoin = "round";
    ctx.fillStyle = input.palette.text;
    for (const hop of input.hops) {
      if (hop.queue_wait_ms == null) continue;
      const resolved = resolveEdge(hop.source_id, hop.dest_id, input.edges, hidden);
      if (!resolved) continue;
      const geom = geoms.get(`${pair(resolved.sourceId, resolved.destId)}\u0000${hop.direction}`);
      if (!geom) continue;
      const mid = cubic(geom, 0.5);
      const label = `+${hop.queue_wait_ms.toFixed(1)}ms`;
      ctx.globalAlpha = 1;
      ctx.lineWidth = 3 * unit;
      ctx.strokeStyle = input.palette.canvas;
      ctx.strokeText(label, mid.x, mid.y - 8 * unit);
      ctx.fillText(label, mid.x, mid.y - 8 * unit);
    }
  }
  const drawn: DrawnParticle[] = [];
  for (const particle of input.particles) {
    const geom = geoms.get(`${pair(particle.sourceId, particle.destId)}\u0000${particle.direction}`);
    if (!geom) continue;
    const hot = !focusing || particle.frameId === input.selectedFrameId || hotEdges.has(pair(particle.sourceId, particle.destId));
    const alpha = hot ? 1 : 0.25;
    const color = input.palette.categories[particle.category] || input.palette.text;
    const head = particle.direction === "upstream" ? 1 - particle.progress : particle.progress;
    const behind = (delta: number) =>
      particle.direction === "upstream" ? Math.min(1, head + delta) : Math.max(0, head - delta);
    if (particle.shape === "comet") {
      const trail = Math.min(0.45, (24 * unit) / Math.max(geom.length, 1));
      const steps = 7;
      ctx.save();
      ctx.lineCap = "round";
      ctx.shadowBlur = 0;
      ctx.strokeStyle = color;
      for (let step = steps; step >= 1; step -= 1) {
        const t1 = behind(trail * ((step - 1) / steps));
        const t0 = behind(trail * (step / steps));
        if (t1 === t0) continue;
        const from = cubic(geom, t0);
        const to = cubic(geom, t1);
        ctx.globalAlpha = alpha * (0.05 + 0.42 * (1 - step / steps));
        ctx.lineWidth = (0.8 + 2.1 * (1 - step / steps)) * unit;
        ctx.beginPath();
        ctx.moveTo(from.x, from.y);
        ctx.lineTo(to.x, to.y);
        ctx.stroke();
      }
      ctx.restore();
    }
    const point = cubic(geom, head);
    const tangent = cubicTangent(geom, head);
    const angle = Math.atan2(tangent.y, tangent.x) + (particle.direction === "upstream" ? Math.PI : 0);
    paintShape(ctx, particle, point.x, point.y, angle, color, alpha);
    drawn.push({ frameId: particle.frameId, x: point.x, y: point.y });
  }
  ctx.globalAlpha = 1;
  return drawn;
}

export function hitParticle(drawn: DrawnParticle[], x: number, y: number, radius: number): number | null {
  let best: number | null = null;
  let bestDistance = radius;
  for (const particle of drawn) {
    if (particle.frameId == null) continue;
    const distance = Math.hypot(particle.x - x, particle.y - y);
    if (distance <= bestDistance) {
      bestDistance = distance;
      best = particle.frameId;
    }
  }
  return best;
}
