import type {
  EventEnvelopeOf,
  FrameCategory,
  FrameDirection,
  FrameHop,
  FrameShape,
  TaxonomyDocument,
} from "../types/protocol";
import { pointAt, polylineLength, slicePolyline, type Point } from "./geometry";
import type { LayoutEdgeGeometry, LayoutResult, TrackGeometry } from "./layoutEngine";

export const MAX_PARTICLES = 400;
export const RIBBON_MIN_WIDTH = 2;
export const RIBBON_MAX_WIDTH = 8;
export const COMET_TRAIL_PX = 24;
export const FIRST_PUSH_SCALE = 1.3;
export const PASSTHROUGH_SCALE = 0.85;
export const PASSTHROUGH_ALPHA = 0.72;
export const SOURCE_RIPPLE_MS = 250;
export const FINAL_BUBBLE_MS = 1500;
export const DIM_ALPHA = 0.25;

/** taxonomy 尚未下发时使用的协议默认形态。颜色仍优先读 taxonomy。 */
export const FALLBACK_FRAME_STYLES: Record<FrameCategory, { color: string; shape: FrameShape }> = {
  audio_in: { color: "#38BDF8", shape: "ribbon" },
  vad_turn: { color: "#A78BFA", shape: "diamond" },
  stt: { color: "#34D399", shape: "pill" },
  llm: { color: "#FBBF24", shape: "comet" },
  tts: { color: "#FB923C", shape: "beam" },
  control: { color: "#F43F5E", shape: "shockwave" },
  metrics: { color: "#94A3B8", shape: "dot" },
  custom: { color: "#2DD4BF", shape: "hex" },
};

export interface ParticleVisual {
  shape: FrameShape;
  color: string;
  scale: number;
  alpha: number;
  glow: boolean;
  lineWidth: number;
  hollow: boolean;
  textSync: boolean;
  shockwave: boolean;
  diameter: number;
}

export interface ParticleSpawnInput {
  frameId: number;
  frameClass?: string;
  frameName?: string;
  category: FrameCategory;
  direction: FrameDirection;
  sourceId: string;
  destId: string;
  firstPush: boolean;
  rms?: number | null;
  summary?: string;
  queueWaitMs?: number | null;
  hopDeltaMs?: number | null;
  interim?: boolean;
  textSync?: boolean;
  color?: string;
  shape?: FrameShape;
}

export interface Particle {
  id: number;
  frameId: number;
  category: FrameCategory;
  direction: FrameDirection;
  sourceId: string;
  destId: string;
  firstPush: boolean;
  rms: number | null;
  summary: string;
  protected: boolean;
  highFreqAudio: boolean;
  queueWaitMs: number | null;
  hopDeltaMs: number | null;
  bornAt: number;
  durationMs: number;
  progress: number;
  x: number;
  y: number;
  alive: boolean;
  pulsed: boolean;
  rippled: boolean;
  visual: ParticleVisual;
}

export interface NodePulse {
  nodeId: string;
  color: string;
  startedAt: number;
  durationMs: number;
  kind: "breath" | "danger";
}

export interface FrameTrace {
  frameId: number;
  hops: readonly FrameHop[];
  color?: string;
}

export interface ParticleHit {
  frameId: number;
  sourceId: string;
  destId: string;
}

export interface ParticleEngineOptions {
  taxonomy?: TaxonomyDocument | null;
  onSelectFrame?: (frameId: number) => void;
  now?: () => number;
}

interface Ripple {
  x: number;
  y: number;
  color: string;
  bornAt: number;
}

interface Bubble {
  x: number;
  y: number;
  text: string;
  color: string;
  bornAt: number;
}

interface ViewTransform {
  x: number;
  y: number;
  scale: number;
}

let nextParticleId = 1;

export function ribbonThickness(rms: number | null | undefined): number {
  const value = typeof rms === "number" && Number.isFinite(rms) ? rms : 0;
  const t = Math.min(1, Math.max(0, value));
  return RIBBON_MIN_WIDTH + t * (RIBBON_MAX_WIDTH - RIBBON_MIN_WIDTH);
}

export function pushVisual(firstPush: boolean): { scale: number; alpha: number; glow: boolean } {
  return firstPush
    ? { scale: FIRST_PUSH_SCALE, alpha: 1, glow: true }
    : { scale: PASSTHROUGH_SCALE, alpha: PASSTHROUGH_ALPHA, glow: false };
}

export function isProtectedFrame(input: { category: FrameCategory; frameClass?: string }): boolean {
  if (input.category === "control") return true;
  return (input.frameClass ?? "").includes("Error");
}

export function isHighFrequencyAudio(input: {
  category: FrameCategory;
  shape: FrameShape;
  textSync?: boolean;
}): boolean {
  if (input.category === "audio_in") return true;
  return input.category === "tts" && input.shape === "beam" && !input.textSync;
}

export function resolveFrameStyle(
  category: FrameCategory,
  taxonomy: TaxonomyDocument | null,
  shape?: FrameShape,
  color?: string,
): { color: string; shape: FrameShape } {
  const fallback = FALLBACK_FRAME_STYLES[category];
  const styled = taxonomy?.categories[category];
  return {
    color: color || styled?.color || fallback.color,
    shape: shape || styled?.shape || fallback.shape,
  };
}

function baseDiameter(shape: FrameShape): number {
  switch (shape) {
    case "diamond":
      return 10;
    case "dot":
      return 3;
    case "hex":
      return 14;
    case "pill":
      return 18;
    case "comet":
      return 8;
    case "shockwave":
      return 12;
    case "ribbon":
    case "beam":
      return 8;
    default:
      return 8;
  }
}

export function describeParticleVisual(
  input: ParticleSpawnInput,
  taxonomy: TaxonomyDocument | null = null,
): ParticleVisual {
  const style = resolveFrameStyle(input.category, taxonomy, input.shape, input.color);
  const shockwave = style.shape === "shockwave" || (input.category === "control" && input.direction === "upstream");
  const shape: FrameShape = shockwave ? "shockwave" : style.shape;
  const motion = pushVisual(input.firstPush);
  const textSync = Boolean(input.textSync);
  return {
    shape,
    color: style.color,
    scale: motion.scale,
    alpha: motion.alpha,
    glow: motion.glow || shockwave,
    lineWidth:
      shape === "ribbon" || (shape === "beam" && !textSync) ? ribbonThickness(input.rms) : shape === "dot" ? 3 : 2,
    hollow: Boolean(input.interim) && shape === "pill",
    textSync,
    shockwave,
    diameter: baseDiameter(shape) * motion.scale,
  };
}

function travelMs(shape: FrameShape): number {
  switch (shape) {
    case "comet":
      return 420;
    case "shockwave":
      return 980;
    case "ribbon":
    case "beam":
      return 760;
    default:
      return 680;
  }
}

export function createParticle(input: ParticleSpawnInput, taxonomy: TaxonomyDocument | null, now: number): Particle {
  const visual = describeParticleVisual(input, taxonomy);
  return {
    id: nextParticleId++,
    frameId: input.frameId,
    category: input.category,
    direction: input.direction,
    sourceId: input.sourceId,
    destId: input.destId,
    firstPush: input.firstPush,
    rms: input.rms ?? null,
    summary: input.summary ?? "",
    protected: isProtectedFrame(input),
    highFreqAudio: isHighFrequencyAudio({ ...input, shape: visual.shape }),
    queueWaitMs: input.queueWaitMs ?? null,
    hopDeltaMs: input.hopDeltaMs ?? null,
    bornAt: now,
    durationMs: travelMs(visual.shape),
    progress: 0,
    x: 0,
    y: 0,
    alive: true,
    pulsed: false,
    rippled: false,
    visual,
  };
}

/**
 * 同屏最多 400。超出时按 FIFO 吃掉最早的高频音频光点；
 * 控制帧和错误帧只挤占非保护粒子，自身不被丢弃。
 */
export function admitParticle(existing: readonly Particle[], incoming: Particle): Particle[] {
  const next = existing.filter((particle) => particle.alive);
  if (next.length < MAX_PARTICLES) {
    next.push(incoming);
    return next;
  }
  const audioIndex = next.findIndex((particle) => particle.highFreqAudio && !particle.protected);
  if (audioIndex >= 0) {
    const removed = next[audioIndex];
    let accepted = incoming;
    if (
      removed &&
      incoming.highFreqAudio &&
      removed.sourceId === incoming.sourceId &&
      removed.destId === incoming.destId
    ) {
      const rms = Math.max(removed.rms ?? 0, incoming.rms ?? 0);
      accepted = {
        ...incoming,
        rms,
        visual: { ...incoming.visual, lineWidth: ribbonThickness(rms) },
      };
    }
    next.splice(audioIndex, 1);
    next.push(accepted);
    return next;
  }
  if (incoming.protected) {
    const disposable = next.findIndex((particle) => !particle.protected);
    if (disposable >= 0) next.splice(disposable, 1);
    next.push(incoming);
    return next;
  }
  return next;
}

export function hopLatencyMs(hops: readonly FrameHop[], index: number): number {
  const hop = hops[index];
  if (!hop) return 0;
  if (index <= 0) return hop.queue_wait_ms ?? 0;
  const previous = hops[index - 1];
  if (!previous) return hop.queue_wait_ms ?? 0;
  return Math.max(0, hop.mono_ms - previous.mono_ms);
}

export function formatHopLatency(ms: number): string {
  return `+${(Math.round(ms * 10) / 10).toFixed(1)}ms`;
}

export function paintParticleGlyph(
  ctx: CanvasRenderingContext2D,
  visual: ParticleVisual,
  x: number,
  y: number,
  timeMs: number,
): void {
  ctx.save();
  ctx.globalAlpha *= visual.alpha;
  ctx.fillStyle = visual.color;
  ctx.strokeStyle = visual.color;
  ctx.lineWidth = Math.max(1.25, visual.lineWidth);
  if (visual.glow) {
    ctx.shadowColor = visual.color;
    ctx.shadowBlur = 12;
  }
  const size = visual.diameter;
  ctx.beginPath();
  switch (visual.shape) {
    case "diamond": {
      ctx.translate(x, y);
      ctx.rotate(timeMs / 280);
      const half = size / 2;
      ctx.moveTo(0, -half);
      ctx.lineTo(half, 0);
      ctx.lineTo(0, half);
      ctx.lineTo(-half, 0);
      ctx.closePath();
      ctx.fill();
      break;
    }
    case "pill": {
      roundRect(ctx, x - size / 2, y - size / 4, size, size / 2, size / 4);
      if (visual.hollow) ctx.stroke();
      else ctx.fill();
      break;
    }
    case "hex": {
      const radius = size / 2;
      for (let step = 0; step < 6; step += 1) {
        const angle = (Math.PI / 3) * step - Math.PI / 6;
        const px = x + radius * Math.cos(angle);
        const py = y + radius * Math.sin(angle);
        if (step === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
      ctx.closePath();
      ctx.fill();
      break;
    }
    case "dot":
      ctx.arc(x, y, Math.max(1.5, size / 2), 0, Math.PI * 2);
      ctx.fill();
      break;
    case "comet":
      ctx.arc(x, y, Math.max(2, size / 2), 0, Math.PI * 2);
      ctx.fill();
      break;
    case "shockwave": {
      const radius = 6 + (size / 12) * 18;
      ctx.arc(x, y, radius, 0, Math.PI * 2);
      ctx.stroke();
      break;
    }
    case "ribbon":
    case "beam":
      ctx.moveTo(x - size, y);
      ctx.lineTo(x + size, y);
      ctx.stroke();
      break;
    default:
      ctx.arc(x, y, 4, 0, Math.PI * 2);
      ctx.fill();
  }
  ctx.restore();
}

function roundRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  width: number,
  height: number,
  radius: number,
): void {
  const r = Math.min(radius, width / 2, height / 2);
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + width, y, x + width, y + height, r);
  ctx.arcTo(x + width, y + height, x, y + height, r);
  ctx.arcTo(x, y + height, x, y, r);
  ctx.arcTo(x, y, x + width, y, r);
  ctx.closePath();
}

function smoothstep(value: number): number {
  const t = Math.min(1, Math.max(0, value));
  return t * t * (3 - 2 * t);
}

function edgeMatchesHop(edge: LayoutEdgeGeometry, hop: FrameHop): boolean {
  const viaHas = (id: string) => edge.viaNodeIds.includes(id);
  if (hop.direction === "downstream") {
    return (
      (edge.sourceId === hop.source_id && edge.targetId === hop.dest_id) ||
      (edge.sourceId === hop.source_id && viaHas(hop.dest_id)) ||
      (viaHas(hop.source_id) && edge.targetId === hop.dest_id) ||
      (viaHas(hop.source_id) && viaHas(hop.dest_id))
    );
  }
  return (
    (edge.targetId === hop.source_id && edge.sourceId === hop.dest_id) ||
    (edge.targetId === hop.source_id && viaHas(hop.dest_id)) ||
    (viaHas(hop.source_id) && edge.sourceId === hop.dest_id) ||
    (viaHas(hop.source_id) && viaHas(hop.dest_id))
  );
}

function trackFor(edge: LayoutEdgeGeometry, direction: FrameDirection): TrackGeometry {
  return direction === "upstream" ? edge.upstreamPath : edge.downstreamPath;
}

export class ParticleEngine {
  private canvas: HTMLCanvasElement | null;
  private readonly options: ParticleEngineOptions;
  private particles: Particle[] = [];
  private ripples: Ripple[] = [];
  private bubbles: Bubble[] = [];
  private pulses: NodePulse[] = [];
  private layout: LayoutResult | null = null;
  private taxonomy: TaxonomyDocument | null;
  private trace: FrameTrace | null = null;
  private frozen = false;
  private visibility: Partial<Record<FrameCategory, boolean>> = {};
  private view: ViewTransform = { x: 0, y: 0, scale: 1 };
  private raf = 0;
  private lastFrame = 0;
  private running = false;
  private dpr = 1;

  constructor(canvas: HTMLCanvasElement | null, options: ParticleEngineOptions = {}) {
    this.canvas = canvas;
    this.options = options;
    this.taxonomy = options.taxonomy ?? null;
  }

  start(): void {
    if (this.running) return;
    this.running = true;
    this.resize();
    this.lastFrame = this.now();
    const loop = (time: number) => {
      if (!this.running) return;
      const dt = Math.min(64, time - this.lastFrame);
      this.lastFrame = time;
      this.step(dt);
      this.draw();
      this.raf = requestAnimationFrame(loop);
    };
    this.raf = requestAnimationFrame(loop);
  }

  stop(): void {
    this.running = false;
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = 0;
  }

  resize(width?: number, height?: number): void {
    const canvas = this.canvas;
    if (!canvas) return;
    const cssWidth = width ?? canvas.clientWidth;
    const cssHeight = height ?? canvas.clientHeight;
    const dpr = typeof window === "undefined" ? 1 : window.devicePixelRatio || 1;
    this.dpr = dpr;
    canvas.width = Math.max(1, Math.floor(cssWidth * dpr));
    canvas.height = Math.max(1, Math.floor(cssHeight * dpr));
  }

  setLayout(layout: LayoutResult | null): void {
    this.layout = layout;
    if (layout) {
      for (const particle of this.particles) this.place(particle);
    }
  }

  setTaxonomy(taxonomy: TaxonomyDocument | null): void {
    this.taxonomy = taxonomy;
  }

  setView(view: Partial<ViewTransform>): void {
    this.view = { ...this.view, ...view };
  }

  setFrozen(frozen: boolean): void {
    this.frozen = frozen;
  }

  setCategoryVisibility(visibility: Partial<Record<FrameCategory, boolean>>): void {
    this.visibility = { ...visibility };
  }

  setTrace(trace: FrameTrace | null): void {
    this.trace = trace;
  }

  /** 选中 frame_id 时高亮整条路径，并准备单跳耗时标注。 */
  setHighlight(frameId: number | null, hops: readonly FrameHop[] = [], color?: string): void {
    this.trace = frameId == null ? null : { frameId, hops, color };
  }

  pushFrame(event: EventEnvelopeOf<"frame.event">, hopDeltaMs?: number | null): void {
    const payload = event.payload;
    this.spawn({
      frameId: payload.frame_id,
      frameClass: payload.frame_class,
      frameName: payload.frame_name,
      category: payload.category,
      direction: payload.direction,
      sourceId: payload.source_id,
      destId: payload.dest_id,
      firstPush: payload.first_push,
      summary: payload.summary,
      queueWaitMs: payload.queue_wait_ms,
      hopDeltaMs: hopDeltaMs ?? null,
      interim: payload.frame_class === "InterimTranscriptionFrame",
      textSync: payload.category === "tts" && payload.frame_class.includes("Text"),
    });
  }

  pushBatch(event: EventEnvelopeOf<"frame.batch">): void {
    const payload = event.payload;
    const frameId = payload.sample_frame_ids[0] ?? 0;
    this.spawn({
      frameId,
      frameClass: payload.frame_class,
      category: payload.category,
      direction: payload.direction,
      sourceId: payload.source_id,
      destId: payload.dest_id,
      firstPush: payload.first_push,
      rms: payload.rms,
      textSync: false,
    });
  }

  spawn(input: ParticleSpawnInput): Particle | null {
    if (!this.acceptsCategory(input.category)) return null;
    const created = createParticle(input, this.taxonomy, this.now());
    this.particles = admitParticle(this.particles, created);
    const accepted = this.particles.find((particle) => particle.id === created.id);
    if (!accepted) return null;
    this.place(accepted);
    if (accepted.visual.shockwave) {
      this.addPulse(accepted.sourceId, accepted.visual.color, "danger", 420);
      this.addPulse(accepted.destId, accepted.visual.color, "danger", 420);
    }
    return accepted;
  }

  step(dtMs: number): void {
    const now = this.now();
    if (!this.frozen) {
      for (const particle of this.particles) {
        particle.progress += dtMs / particle.durationMs;
        if (particle.progress >= 1) {
          particle.progress = 1;
          particle.alive = false;
          this.finish(particle, now);
        } else {
          this.place(particle);
          if (!particle.pulsed && particle.progress >= 0.86) {
            particle.pulsed = true;
            this.addPulse(
              particle.destId,
              particle.visual.color,
              particle.visual.shockwave ? "danger" : "breath",
              particle.visual.shockwave ? 420 : 360,
            );
          }
        }
      }
    } else {
      for (const particle of this.particles) this.place(particle);
    }
    this.particles = this.particles.filter((particle) => particle.alive);
    this.ripples = this.ripples.filter((ripple) => now - ripple.bornAt < SOURCE_RIPPLE_MS);
    this.bubbles = this.bubbles.filter((bubble) => now - bubble.bornAt < FINAL_BUBBLE_MS);
    this.pulses = this.pulses.filter((pulse) => now - pulse.startedAt < pulse.durationMs);
  }

  draw(): void {
    const canvas = this.canvas;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const now = this.now();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.setTransform(this.dpr * this.view.scale, 0, 0, this.dpr * this.view.scale, this.dpr * this.view.x, this.dpr * this.view.y);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    this.drawEdges(ctx);
    this.drawRipples(ctx, now);
    for (const particle of this.particles) this.drawParticle(ctx, particle, now);
    this.drawBubbles(ctx, now);
    this.drawHopLabels(ctx);
  }

  activeCount(): number {
    return this.particles.length;
  }

  getPulses(now = this.now()): NodePulse[] {
    return this.pulses.filter((pulse) => now - pulse.startedAt < pulse.durationMs);
  }

  hitTest(x: number, y: number): ParticleHit | null {
    const worldX = (x - this.view.x) / this.view.scale;
    const worldY = (y - this.view.y) / this.view.scale;
    let best: Particle | null = null;
    let bestDistance = 16;
    for (const particle of this.particles) {
      const distance = Math.hypot(particle.x - worldX, particle.y - worldY);
      const radius = Math.max(14, particle.visual.diameter);
      if (distance <= radius && distance < bestDistance) {
        best = particle;
        bestDistance = distance;
      }
    }
    if (!best) return null;
    const hit = { frameId: best.frameId, sourceId: best.sourceId, destId: best.destId };
    if (this.frozen) this.options.onSelectFrame?.(hit.frameId);
    return hit;
  }

  private now(): number {
    return this.options.now?.() ?? (typeof performance === "undefined" ? Date.now() : performance.now());
  }

  private acceptsCategory(category: FrameCategory): boolean {
    const override = this.visibility[category];
    if (override != null) return override;
    const styled = this.taxonomy?.categories[category]?.default_visible;
    if (styled != null) return styled;
    return category !== "metrics";
  }

  private emitRipple(particle: Particle): void {
    const node = this.layout?.nodes.find((item) => item.id === particle.sourceId && item.visible);
    if (!node) return;
    const side = node.flow === "ltr" ? node.x + node.width : node.x;
    this.ripples.push({
      x: side,
      y: node.y + node.height / 2,
      color: particle.visual.color,
      bornAt: this.now(),
    });
  }

  private addPulse(nodeId: string, color: string, kind: NodePulse["kind"], durationMs: number): void {
    if (!nodeId) return;
    this.pulses.push({ nodeId, color, kind, durationMs, startedAt: this.now() });
  }

  private finish(particle: Particle, now: number): void {
    if (particle.visual.shape === "pill" && !particle.visual.hollow && particle.summary) {
      this.bubbles.push({
        x: particle.x,
        y: particle.y - 16,
        text: particle.summary.slice(0, 120),
        color: particle.visual.color,
        bornAt: now,
      });
    }
  }

  private findEdge(sourceId: string, destId: string, direction: FrameDirection): LayoutEdgeGeometry | undefined {
    const edges = this.layout?.edges ?? [];
    const hop: FrameHop = {
      source_id: sourceId,
      dest_id: destId,
      direction,
      first_push: false,
      queue_wait_ms: null,
      mono_ms: 0,
      seq: 0,
    };
    return edges.find((edge) => edgeMatchesHop(edge, hop));
  }

  private place(particle: Particle): void {
    const edge = this.findEdge(particle.sourceId, particle.destId, particle.direction);
    const samples = edge ? trackFor(edge, particle.direction).samples : [];
    if (samples.length === 0) return;
    const point = pointAt(samples, smoothstep(particle.progress));
    particle.x = point.x;
    particle.y = point.y;
    if (particle.firstPush && !particle.rippled) {
      particle.rippled = true;
      this.emitRipple(particle);
    }
  }

  private drawEdges(ctx: CanvasRenderingContext2D): void {
    const edges = this.layout?.edges ?? [];
    const tracing = this.trace != null;
    for (const edge of edges) {
      const hot = this.edgeIsHot(edge);
      const focused = this.trace ? this.trace.hops.some((hop) => edgeMatchesHop(edge, hop)) : false;
      ctx.save();
      ctx.globalAlpha = tracing && !focused ? DIM_ALPHA : 1;
      this.strokeTrack(ctx, edge.downstreamPath, focused && this.trace?.color ? this.trace.color : "rgba(148, 163, 184, 0.5)", false, 1.4);
      this.strokeTrack(
        ctx,
        edge.upstreamPath,
        hot || (focused && this.trace?.hops.some((hop) => hop.direction === "upstream" && edgeMatchesHop(edge, hop)))
          ? this.trace?.color && focused
            ? this.trace.color
            : FALLBACK_FRAME_STYLES.control.color
          : "rgba(148, 163, 184, 0.28)",
        !(hot || focused),
        hot ? 2.2 : 1.2,
      );
      ctx.restore();
    }
  }

  private edgeIsHot(edge: LayoutEdgeGeometry): boolean {
    return this.particles.some(
      (particle) =>
        particle.alive &&
        particle.visual.shockwave &&
        particle.direction === "upstream" &&
        edgeMatchesHop(edge, {
          source_id: particle.sourceId,
          dest_id: particle.destId,
          direction: particle.direction,
          first_push: particle.firstPush,
          queue_wait_ms: particle.queueWaitMs,
          mono_ms: 0,
          seq: 0,
        }),
    );
  }

  private strokeTrack(
    ctx: CanvasRenderingContext2D,
    track: TrackGeometry,
    color: string,
    dashed: boolean,
    width: number,
  ): void {
    const points = track.samples.length > 1 ? track.samples : track.points;
    if (points.length < 2) return;
    ctx.beginPath();
    const first = points[0];
    if (!first) return;
    ctx.moveTo(first.x, first.y);
    for (let index = 1; index < points.length; index += 1) {
      const point = points[index];
      if (point) ctx.lineTo(point.x, point.y);
    }
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.setLineDash(dashed ? [5, 5] : []);
    ctx.stroke();
    ctx.setLineDash([]);
    if (track.arrow) {
      ctx.beginPath();
      ctx.moveTo(track.arrow.tip.x, track.arrow.tip.y);
      ctx.lineTo(track.arrow.left.x, track.arrow.left.y);
      ctx.lineTo(track.arrow.right.x, track.arrow.right.y);
      ctx.closePath();
      ctx.fillStyle = color;
      ctx.fill();
    }
  }

  private drawParticle(ctx: CanvasRenderingContext2D, particle: Particle, now: number): void {
    const focused = this.trace == null || this.trace.frameId === particle.frameId;
    ctx.save();
    ctx.globalAlpha = focused ? 1 : DIM_ALPHA;
    const edge = this.findEdge(particle.sourceId, particle.destId, particle.direction);
    const samples = edge ? trackFor(edge, particle.direction).samples : [];
    if (particle.visual.shape === "ribbon" || (particle.visual.shape === "beam" && !particle.visual.textSync)) {
      this.drawRibbon(ctx, samples, particle);
    } else if (particle.visual.shape === "comet" && samples.length > 1) {
      this.drawComet(ctx, samples, particle);
    } else if (particle.visual.shockwave && samples.length > 1) {
      this.drawShockwave(ctx, samples, particle, now);
    }
    paintParticleGlyph(ctx, particle.visual, particle.x, particle.y, now - particle.bornAt);
    ctx.restore();
  }

  private drawRibbon(ctx: CanvasRenderingContext2D, samples: readonly Point[], particle: Particle): void {
    if (samples.length < 2) return;
    const t = smoothstep(particle.progress);
    const slice = slicePolyline(samples, Math.max(0, t - 0.22), t);
    if (slice.length < 2) return;
    ctx.save();
    ctx.globalAlpha *= particle.visual.alpha;
    ctx.strokeStyle = particle.visual.color;
    ctx.lineWidth = particle.visual.lineWidth * (particle.visual.textSync ? 0.45 : 1);
    ctx.lineCap = "round";
    if (particle.visual.glow) {
      ctx.shadowColor = particle.visual.color;
      ctx.shadowBlur = 14;
    }
    ctx.beginPath();
    const first = slice[0];
    if (!first) {
      ctx.restore();
      return;
    }
    ctx.moveTo(first.x, first.y);
    for (let index = 1; index < slice.length; index += 1) {
      const point = slice[index];
      if (point) ctx.lineTo(point.x, point.y);
    }
    ctx.stroke();
    ctx.restore();
  }

  private drawComet(ctx: CanvasRenderingContext2D, samples: readonly Point[], particle: Particle): void {
    const length = polylineLength(samples);
    const t = smoothstep(particle.progress);
    const back = length <= 0 ? 0 : Math.max(0, t - COMET_TRAIL_PX / length);
    const slice = slicePolyline(samples, back, t);
    if (slice.length < 2) return;
    const start = slice[0];
    const end = slice[slice.length - 1];
    if (!start || !end) return;
    const gradient = ctx.createLinearGradient(start.x, start.y, end.x, end.y);
    gradient.addColorStop(0, fadeColor(particle.visual.color, 0));
    gradient.addColorStop(1, particle.visual.color);
    ctx.save();
    ctx.strokeStyle = gradient;
    ctx.lineWidth = 2.4 * particle.visual.scale;
    ctx.beginPath();
    ctx.moveTo(start.x, start.y);
    for (let index = 1; index < slice.length; index += 1) {
      const point = slice[index];
      if (point) ctx.lineTo(point.x, point.y);
    }
    ctx.stroke();
    ctx.restore();
  }

  private drawShockwave(ctx: CanvasRenderingContext2D, samples: readonly Point[], particle: Particle, now: number): void {
    const head = pointAt(samples, smoothstep(particle.progress));
    ctx.save();
    ctx.strokeStyle = particle.visual.color;
    ctx.globalAlpha *= particle.visual.alpha;
    for (let ring = 0; ring < 3; ring += 1) {
      const age = ((now - particle.bornAt) / 280 + ring * 0.33) % 1;
      ctx.beginPath();
      ctx.globalAlpha = (1 - age) * 0.85;
      ctx.lineWidth = 1.5;
      ctx.arc(head.x, head.y, 5 + age * 26, 0, Math.PI * 2);
      ctx.stroke();
    }
    ctx.restore();
  }

  private drawRipples(ctx: CanvasRenderingContext2D, now: number): void {
    for (const ripple of this.ripples) {
      const age = (now - ripple.bornAt) / SOURCE_RIPPLE_MS;
      ctx.save();
      ctx.beginPath();
      ctx.strokeStyle = ripple.color;
      ctx.globalAlpha = 1 - age;
      ctx.lineWidth = 1.5;
      ctx.arc(ripple.x, ripple.y, 6 + age * 18, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }
  }

  private drawBubbles(ctx: CanvasRenderingContext2D, now: number): void {
    ctx.save();
    ctx.font = '500 11px "Inter", "Noto Sans SC", sans-serif';
    ctx.textBaseline = "middle";
    for (const bubble of this.bubbles) {
      const age = (now - bubble.bornAt) / FINAL_BUBBLE_MS;
      const width = Math.min(220, ctx.measureText(bubble.text).width + 12);
      ctx.globalAlpha = 1 - age;
      ctx.fillStyle = "rgba(14, 20, 32, 0.92)";
      ctx.beginPath();
      roundRect(ctx, bubble.x + 8, bubble.y - 9, width, 18, 9);
      ctx.fill();
      ctx.fillStyle = bubble.color;
      ctx.fillText(bubble.text, bubble.x + 14, bubble.y, 208);
    }
    ctx.restore();
  }

  private drawHopLabels(ctx: CanvasRenderingContext2D): void {
    const trace = this.trace;
    const layout = this.layout;
    if (!trace || !layout) return;
    ctx.save();
    ctx.font = '500 11px "JetBrains Mono", ui-monospace, monospace';
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const used = new Map<string, number>();
    trace.hops.forEach((hop, index) => {
      const edge = layout.edges.find((item) => edgeMatchesHop(item, hop));
      if (!edge) return;
      const track = trackFor(edge, hop.direction);
      const stack = used.get(edge.id) ?? 0;
      used.set(edge.id, stack + 1);
      const anchor = track.labelAnchor;
      const label = formatHopLatency(hopLatencyMs(trace.hops, index));
      const y = anchor.y - 12 - stack * 14;
      const width = ctx.measureText(label).width + 10;
      ctx.globalAlpha = 1;
      ctx.fillStyle = "rgba(27, 38, 59, 0.92)";
      ctx.beginPath();
      roundRect(ctx, anchor.x - width / 2, y - 8, width, 16, 8);
      ctx.fill();
      ctx.fillStyle = trace.color || "#F8FAFC";
      ctx.fillText(label, anchor.x, y);
    });
    ctx.restore();
  }
}

function fadeColor(color: string, alpha: number): string {
  const match = /^#([\da-f]{6})$/i.exec(color.trim());
  if (!match?.[1]) return color;
  const raw = match[1];
  const red = Number.parseInt(raw.slice(0, 2), 16);
  const green = Number.parseInt(raw.slice(2, 4), 16);
  const blue = Number.parseInt(raw.slice(4, 6), 16);
  return `rgba(${red}, ${green}, ${blue}, ${alpha})`;
}
