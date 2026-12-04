import {
  FRAME_RING_CAPACITY,
  type EventEnvelope,
  type FrameCategory,
  type FrameHop,
  type NodeRuntimeStats,
  type ObservatoryFilter,
  type ServiceHealthEntry,
  type SessionHelloPayload,
  type TaxonomyDocument,
  type Topology,
  type TopologyEdge,
  type TopologyGroup,
  type TopologyNode,
  type TopologyPatchPayload,
  type TurnEventPayload,
  type TurnMilestones,
  type WidgetSlot,
} from "../types/protocol";

export interface PresentedSession {
  sessionId: string | null;
  hello: SessionHelloPayload | null;
  topology: Topology;
  nodeStats: Record<string, NodeRuntimeStats>;
  turns: TurnEventPayload[];
  frameHops: Record<number, FrameHop[]>;
  services: ServiceHealthEntry[];
}

const MILESTONE_KEYS = [
  "vad_start",
  "vad_stop",
  "stt_final",
  "llm_first_token",
  "tts_first_audio",
  "playback_start",
  "turn_end",
] as const satisfies readonly (keyof TurnMilestones)[];

const DEFAULT_VISIBLE: Record<FrameCategory, boolean> = {
  audio_in: true,
  vad_turn: true,
  stt: true,
  llm: true,
  tts: true,
  control: true,
  metrics: false,
  custom: true,
};

export function emptyTopology(): Topology {
  return { groups: [], nodes: [], edges: [], external_services: [] };
}

export function emptyPresented(): PresentedSession {
  return {
    sessionId: null,
    hello: null,
    topology: emptyTopology(),
    nodeStats: {},
    turns: [],
    frameHops: {},
    services: [],
  };
}

export function emptyNodeStats(): NodeRuntimeStats {
  return {
    status: "idle",
    in_fps: 0,
    out_fps: 0,
    ttfb_ms: null,
    widgets: [],
    detail: null,
  };
}

export function ringDurationMs(events: readonly EventEnvelope[]): number {
  let duration = 0;
  for (const event of events) {
    if (event.mono_ms > duration) duration = event.mono_ms;
    if (event.type === "session.bye" && event.payload.duration_ms > duration) {
      duration = event.payload.duration_ms;
    }
  }
  return duration;
}

export function appendRing(events: readonly EventEnvelope[], event: EventEnvelope): EventEnvelope[] {
  if (
    events.some(
      (item) => item.session_id === event.session_id && item.seq === event.seq && item.type === event.type,
    )
  ) {
    return events as EventEnvelope[];
  }
  const next =
    events.length >= FRAME_RING_CAPACITY
      ? events.slice(events.length - FRAME_RING_CAPACITY + 1)
      : events.slice();
  next.push(event);
  return next;
}

export function projectSnapshot(events: readonly EventEnvelope[], cursorMs: number): PresentedSession {
  const ordered = events
    .filter((event) => event.mono_ms <= cursorMs + 1e-9)
    .slice()
    .sort((a, b) => a.mono_ms - b.mono_ms || a.seq - b.seq || a.session_id.localeCompare(b.session_id));
  const presented = emptyPresented();
  const stamps: FpsStamp[] = [];
  for (const event of ordered) applyEventToSnapshot(presented, event, stamps);
  finalizeFps(presented, stamps, cursorMs);
  return presented;
}

export function presentedFromState(state: {
  sessionId: string | null;
  hello: SessionHelloPayload | null;
  topology: Topology;
  nodeStats: Record<string, NodeRuntimeStats>;
  turns: TurnEventPayload[];
  frameHops: Record<number, FrameHop[]>;
  services: ServiceHealthEntry[];
}): PresentedSession {
  const nodeStats: Record<string, NodeRuntimeStats> = {};
  for (const [id, stats] of Object.entries(state.nodeStats)) {
    nodeStats[id] = { ...stats, widgets: stats.widgets };
  }
  return {
    sessionId: state.sessionId,
    hello: state.hello,
    topology: cloneTopology(state.topology),
    nodeStats,
    turns: state.turns,
    frameHops: { ...state.frameHops },
    services: state.services,
  };
}

/** 直播时只折这一条事件，避免每条消息重放整段历史。 */
export function extendPresented(
  previous: PresentedSession,
  event: EventEnvelope,
  stamps: FpsStamp[],
  cursorMs: number,
): PresentedSession {
  const presented = presentedFromState(previous);
  applyEventToSnapshot(presented, event, stamps);
  const windowStart = cursorMs - 1000;
  if (stamps.length > 2000) {
    const kept = stamps.filter((stamp) => stamp.t > windowStart);
    stamps.length = 0;
    stamps.push(...kept);
  }
  finalizeFps(presented, stamps, cursorMs);
  return presented;
}

export function pruneHops(
  hops: Record<number, FrameHop[]>,
  events: readonly EventEnvelope[],
): Record<number, FrameHop[]> {
  const seqs = new Set(events.map((event) => event.seq));
  const next: Record<number, FrameHop[]> = {};
  for (const [id, list] of Object.entries(hops)) {
    const kept = list.filter((hop) => seqs.has(hop.seq));
    if (kept.length > 0) next[Number(id)] = kept;
  }
  return next;
}

interface FpsStamp {
  id: string;
  dir: "in" | "out";
  t: number;
  n: number;
}

function applyEventToSnapshot(presented: PresentedSession, event: EventEnvelope, stamps: FpsStamp[]): void {
  switch (event.type) {
    case "session.hello":
      presented.sessionId = event.session_id;
      presented.hello = event.payload;
      presented.topology = cloneTopology(event.payload.topology);
      presented.nodeStats = {};
      presented.turns = [];
      presented.frameHops = {};
      for (const node of presented.topology.nodes) {
        presented.nodeStats[node.id] = emptyNodeStats();
      }
      return;
    case "topology.patch":
      mergePatch(presented, event.payload);
      return;
    case "frame.event": {
      const payload = event.payload;
      pushHop(presented, payload.frame_id, {
        source_id: payload.source_id,
        dest_id: payload.dest_id,
        direction: payload.direction,
        first_push: payload.first_push,
        queue_wait_ms: payload.queue_wait_ms,
        mono_ms: event.mono_ms,
        seq: event.seq,
      });
      noteFlow(presented, stamps, payload.source_id, payload.dest_id, event.mono_ms, 1);
      if (payload.frame_class === "ErrorFrame") {
        const stats = ensureStats(presented, payload.source_id);
        stats.status = "error";
        stats.detail = payload.summary || "ErrorFrame";
      }
      return;
    }
    case "frame.batch": {
      const payload = event.payload;
      const ids = payload.sample_frame_ids.length > 0 ? payload.sample_frame_ids : [];
      for (const frameId of ids) {
        pushHop(presented, frameId, {
          source_id: payload.source_id,
          dest_id: payload.dest_id,
          direction: payload.direction,
          first_push: payload.first_push,
          queue_wait_ms: null,
          mono_ms: event.mono_ms,
          seq: event.seq,
        });
      }
      noteFlow(presented, stamps, payload.source_id, payload.dest_id, event.mono_ms, payload.count);
      return;
    }
    case "processor.state": {
      const stats = ensureStats(presented, event.payload.processor_id);
      stats.status = event.payload.status;
      stats.widgets = event.payload.widgets.map(cloneWidget);
      return;
    }
    case "metrics.event":
      if (event.payload.kind === "ttfb") {
        ensureStats(presented, event.payload.processor_id).ttfb_ms = event.payload.value;
      }
      return;
    case "turn.event":
      presented.turns = mergeTurn(presented.turns, event.payload);
      return;
    case "service.health":
      presented.services = mergeServices(presented.services, event.payload.services);
      return;
    case "session.bye":
      return;
    default:
      return;
  }
}

function noteFlow(
  presented: PresentedSession,
  stamps: FpsStamp[],
  sourceId: string,
  destId: string,
  monoMs: number,
  count: number,
): void {
  const amount = Math.max(0, count);
  touch(presented, sourceId);
  touch(presented, destId);
  stamps.push({ id: sourceId, dir: "out", t: monoMs, n: amount });
  stamps.push({ id: destId, dir: "in", t: monoMs, n: amount });
}

function touch(presented: PresentedSession, nodeId: string): void {
  if (!nodeId) return;
  const stats = ensureStats(presented, nodeId);
  if (stats.status === "idle") stats.status = "active";
}

function finalizeFps(presented: PresentedSession, stamps: readonly FpsStamp[], cursorMs: number): void {
  const totals = new Map<string, { in: number; out: number }>();
  const windowStart = cursorMs - 1000;
  for (const stamp of stamps) {
    if (stamp.t <= windowStart || stamp.t > cursorMs + 1e-9) continue;
    const bucket = totals.get(stamp.id) ?? { in: 0, out: 0 };
    if (stamp.dir === "in") bucket.in += stamp.n;
    else bucket.out += stamp.n;
    totals.set(stamp.id, bucket);
  }
  for (const stats of Object.values(presented.nodeStats)) {
    stats.in_fps = 0;
    stats.out_fps = 0;
  }
  for (const [id, bucket] of totals) {
    const stats = ensureStats(presented, id);
    stats.in_fps = bucket.in;
    stats.out_fps = bucket.out;
  }
}

function pushHop(presented: PresentedSession, frameId: number, hop: FrameHop): void {
  const previous = presented.frameHops[frameId];
  const list = previous ? previous.slice() : [];
  list.push(hop);
  presented.frameHops[frameId] = list;
}

function mergePatch(presented: PresentedSession, patch: TopologyPatchPayload): void {
  for (const group of patch.add_groups) upsert(presented.topology.groups, group, (item) => item.id === group.id);
  for (const node of patch.add_nodes) {
    upsert(
      presented.topology.nodes,
      { ...node, meta: { ...node.meta } },
      (item) => item.id === node.id,
    );
    if (!presented.nodeStats[node.id]) presented.nodeStats[node.id] = emptyNodeStats();
  }
  for (const edge of patch.add_edges) upsert(presented.topology.edges, { ...edge }, (item) => item.id === edge.id);
  for (const update of patch.update_nodes) {
    const stats = ensureStats(presented, update.id);
    stats.status = update.status;
    stats.detail = update.detail;
  }
}

function upsert<T>(list: T[], value: T, same: (item: T) => boolean): void {
  const index = list.findIndex(same);
  if (index < 0) list.push(value);
  else list[index] = value;
}

function mergeTurn(turns: TurnEventPayload[], incoming: TurnEventPayload): TurnEventPayload[] {
  const index = turns.findIndex((turn) => turn.turn_id === incoming.turn_id);
  if (index < 0) {
    return [...turns, copyTurn(incoming)].sort((a, b) => a.turn_id - b.turn_id);
  }
  const previous = turns[index];
  if (!previous) return turns;
  const next = turns.slice();
  next[index] = {
    turn_id: incoming.turn_id,
    phase: incoming.phase,
    user_interim: incoming.user_interim,
    user_final: incoming.user_final.length > 0 ? incoming.user_final : previous.user_final,
    llm_text_delta: previous.llm_text_delta + incoming.llm_text_delta,
    tts_spoken_delta: previous.tts_spoken_delta + incoming.tts_spoken_delta,
    interrupted: incoming.interrupted,
    milestones_ms: mergeMilestones(previous.milestones_ms, incoming.milestones_ms),
  };
  return next;
}

function copyTurn(turn: TurnEventPayload): TurnEventPayload {
  return { ...turn, milestones_ms: { ...turn.milestones_ms } };
}

function mergeMilestones(previous: TurnMilestones, incoming: TurnMilestones): TurnMilestones {
  const merged: TurnMilestones = { ...previous };
  for (const key of MILESTONE_KEYS) {
    const value = incoming[key];
    if (value != null) merged[key] = value;
  }
  return merged;
}

function mergeServices(current: ServiceHealthEntry[], incoming: readonly ServiceHealthEntry[]): ServiceHealthEntry[] {
  const next = current.map((service) => ({ ...service }));
  for (const service of incoming) {
    const index = next.findIndex((item) => item.id === service.id);
    if (index < 0) next.push({ ...service });
    else next[index] = { ...service };
  }
  return next;
}

function ensureStats(presented: PresentedSession, nodeId: string): NodeRuntimeStats {
  const existing = presented.nodeStats[nodeId];
  if (existing) return existing;
  const created = emptyNodeStats();
  presented.nodeStats[nodeId] = created;
  return created;
}

function cloneTopology(topology: Topology): Topology {
  return {
    groups: topology.groups.map(cloneGroup),
    nodes: topology.nodes.map(cloneNode),
    edges: topology.edges.map(cloneEdge),
    external_services: topology.external_services.map((service) => ({ ...service })),
  };
}

function cloneGroup(group: TopologyGroup): TopologyGroup {
  return { ...group };
}

function cloneNode(node: TopologyNode): TopologyNode {
  return { ...node, meta: { ...node.meta } };
}

function cloneEdge(edge: TopologyEdge): TopologyEdge {
  return { ...edge };
}

function cloneWidget(widget: WidgetSlot): WidgetSlot {
  if (widget.type === "sparkline" && Array.isArray(widget.value)) {
    return { ...widget, value: [...widget.value] };
  }
  return { ...widget };
}

export function categoryVisible(
  category: FrameCategory,
  filter: ObservatoryFilter,
  taxonomy: TaxonomyDocument | null,
): boolean {
  const override = filter.categories?.[category];
  if (override != null) return override;
  return taxonomy?.categories[category]?.default_visible ?? DEFAULT_VISIBLE[category];
}

export function isFrameEvent(event: EventEnvelope): event is Extract<EventEnvelope, { type: "frame.event" | "frame.batch" }> {
  return event.type === "frame.event" || event.type === "frame.batch";
}

export function frameMatchesFilter(
  event: Extract<EventEnvelope, { type: "frame.event" | "frame.batch" }>,
  filter: ObservatoryFilter,
  taxonomy: TaxonomyDocument | null,
): boolean {
  const category = event.payload.category;
  if (!categoryVisible(category, filter, taxonomy)) return false;
  if (filter.direction && event.payload.direction !== filter.direction) return false;
  if (filter.first_push_only && !event.payload.first_push) return false;
  const query = filter.query.trim().toLowerCase();
  if (!query) return true;
  return frameHaystack(event).toLowerCase().includes(query);
}

function frameHaystack(event: Extract<EventEnvelope, { type: "frame.event" | "frame.batch" }>): string {
  if (event.type === "frame.event") {
    const payload = event.payload;
    return [
      payload.frame_name,
      payload.frame_class,
      payload.summary,
      payload.category,
      payload.direction,
      String(payload.frame_id),
      JSON.stringify(payload.fields),
    ].join("\n");
  }
  const payload = event.payload;
  return [payload.frame_class, payload.category, payload.direction, payload.sample_frame_ids.join(" ")].join("\n");
}

export function selectVisibleFrames(
  events: readonly EventEnvelope[],
  filter: ObservatoryFilter,
  taxonomy: TaxonomyDocument | null,
  cursorMs: number,
): EventEnvelope[] {
  return events.filter((event) => {
    if (event.mono_ms > cursorMs + 1e-9) return false;
    if (!isFrameEvent(event)) return false;
    return frameMatchesFilter(event, filter, taxonomy);
  });
}
