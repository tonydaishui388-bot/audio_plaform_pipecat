import type {
  EventEnvelope,
  FrameCategory,
  FrameEventPayload,
  FrameHop,
  JsonValue,
  MetricKind,
  NodeRuntimeStats,
  ProcessorRole,
  TaxonomyDocument,
  Topology,
  TopologyNode,
  TurnEventPayload,
  TurnMilestones,
  TurnPhase,
} from "../types/protocol";
import { isCategoryVisible } from "./categories";
import type { ObservatoryFilter } from "../types/protocol";
import { mergeText } from "./textMerge";

export interface FoldedTurn {
  turnId: number;
  phase: TurnPhase;
  interrupted: boolean;
  userInterim: string;
  userFinal: string;
  llmText: string;
  ttsText: string;
  milestones: TurnMilestones;
}

const EMPTY_MILESTONES: TurnMilestones = {
  vad_start: null,
  vad_stop: null,
  stt_final: null,
  llm_first_token: null,
  tts_first_audio: null,
  playback_start: null,
  turn_end: null,
};

function mergeMilestones(prev: TurnMilestones, next: TurnMilestones): TurnMilestones {
  return {
    vad_start: next.vad_start ?? prev.vad_start,
    vad_stop: next.vad_stop ?? prev.vad_stop,
    stt_final: next.stt_final ?? prev.stt_final,
    llm_first_token: next.llm_first_token ?? prev.llm_first_token,
    tts_first_audio: next.tts_first_audio ?? prev.tts_first_audio,
    playback_start: next.playback_start ?? prev.playback_start,
    turn_end: next.turn_end ?? prev.turn_end,
  };
}

export function foldTurns(turns: TurnEventPayload[]): FoldedTurn[] {
  const order: number[] = [];
  const byId = new Map<number, FoldedTurn>();
  for (const turn of turns) {
    const current = byId.get(turn.turn_id);
    if (!current) {
      order.push(turn.turn_id);
      byId.set(turn.turn_id, {
        turnId: turn.turn_id,
        phase: turn.phase,
        interrupted: turn.interrupted,
        userInterim: turn.user_interim,
        userFinal: turn.user_final,
        llmText: turn.llm_text_delta,
        ttsText: turn.tts_spoken_delta,
        milestones: { ...turn.milestones_ms },
      });
      continue;
    }
    current.phase = turn.phase;
    current.interrupted = current.interrupted || turn.interrupted;
    current.userInterim = mergeText(current.userInterim, turn.user_interim);
    current.userFinal = mergeText(current.userFinal, turn.user_final);
    current.llmText = mergeText(current.llmText, turn.llm_text_delta);
    current.ttsText = mergeText(current.ttsText, turn.tts_spoken_delta);
    current.milestones = mergeMilestones(current.milestones, turn.milestones_ms);
  }
  return order.map((id) => byId.get(id) ?? emptyFold(id));
}

function emptyFold(turnId: number): FoldedTurn {
  return {
    turnId,
    phase: "user_speaking",
    interrupted: false,
    userInterim: "",
    userFinal: "",
    llmText: "",
    ttsText: "",
    milestones: { ...EMPTY_MILESTONES },
  };
}

export function activeTurn(turns: FoldedTurn[], selectedTurnId: number | null): FoldedTurn | null {
  if (turns.length === 0) return null;
  if (selectedTurnId != null) {
    return turns.find((turn) => turn.turnId === selectedTurnId) ?? turns[turns.length - 1] ?? null;
  }
  return turns[turns.length - 1] ?? null;
}

function span(from: number | null, to: number | null): number | null {
  if (from == null || to == null || !Number.isFinite(from) || !Number.isFinite(to)) return null;
  if (to < from) return null;
  return to - from;
}

function latestMetric(
  events: EventEnvelope[],
  kind: MetricKind,
  turnId: number | null,
  accept: (processorId: string) => boolean,
): number | null {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (!event || event.type !== "metrics.event") continue;
    if (event.payload.kind !== kind) continue;
    if (turnId != null && event.payload.turn_id !== turnId) continue;
    if (!accept(event.payload.processor_id)) continue;
    return event.payload.value;
  }
  return null;
}

export interface KpiValues {
  e2eMs: number | null;
  sttMs: number | null;
  llmMs: number | null;
  ttsMs: number | null;
  fps: number | null;
}

export function deriveKpis(
  events: EventEnvelope[],
  turns: FoldedTurn[],
  selectedTurnId: number | null,
  nodes: TopologyNode[],
  nodeStats: Record<string, NodeRuntimeStats>,
): KpiValues {
  const turn = activeTurn(turns, selectedTurnId);
  const milestones = turn?.milestones;
  const roleOf = new Map<string, ProcessorRole>(nodes.map((node) => [node.id, node.role]));
  const turnId = turn?.turnId ?? null;
  const metricE2e = latestMetric(events, "e2e_latency_ms", turnId, () => true);
  const metricStt = latestMetric(events, "ttfb", turnId, (id) => roleOf.get(id) === "stt");
  const metricLlm = latestMetric(events, "ttfb", turnId, (id) => roleOf.get(id) === "llm");
  const metricTts = latestMetric(events, "ttfb", turnId, (id) => roleOf.get(id) === "tts");
  const stats = Object.values(nodeStats);
  return {
    e2eMs:
      metricE2e ??
      span(milestones?.vad_stop ?? null, milestones?.turn_end ?? null) ??
      span(milestones?.vad_stop ?? null, milestones?.playback_start ?? null),
    sttMs: span(milestones?.vad_stop ?? null, milestones?.stt_final ?? null) ?? metricStt,
    llmMs: span(milestones?.stt_final ?? null, milestones?.llm_first_token ?? null) ?? metricLlm,
    ttsMs: span(milestones?.llm_first_token ?? null, milestones?.tts_first_audio ?? null) ?? metricTts,
    fps: stats.length === 0 ? null : stats.reduce((sum, item) => sum + item.out_fps, 0),
  };
}

export interface WaterfallBar {
  id: string;
  label: string;
  startMs: number;
  durationMs: number;
  className: string;
  frameId: number | null;
  kind: "stage" | "processor";
}

export interface WaterfallModel {
  turn: FoldedTurn | null;
  bars: WaterfallBar[];
  bottleneck: WaterfallBar | null;
  bottleneckPct: number | null;
  axisMs: number;
}

function findFrame(
  events: EventEnvelope[],
  turnId: number,
  pred: (frame: FrameEventPayload) => boolean,
): number | null {
  let fallback: number | null = null;
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (!event || event.type !== "frame.event") continue;
    const frame = event.payload;
    if (frame.turn_id !== turnId || !pred(frame)) continue;
    if (frame.first_push) return frame.frame_id;
    fallback ??= frame.frame_id;
  }
  return fallback;
}

function originOf(milestones: TurnMilestones): number | null {
  return (
    milestones.vad_stop ??
    milestones.vad_start ??
    milestones.stt_final ??
    milestones.llm_first_token ??
    milestones.tts_first_audio ??
    milestones.playback_start ??
    milestones.turn_end
  );
}

export function buildWaterfall(
  events: EventEnvelope[],
  turns: FoldedTurn[],
  selectedTurnId: number | null,
  nodes: TopologyNode[],
): WaterfallModel {
  const turn = activeTurn(turns, selectedTurnId);
  if (!turn) {
    return { turn: null, bars: [], bottleneck: null, bottleneckPct: null, axisMs: 1 };
  }
  const origin = originOf(turn.milestones);
  const bars: WaterfallBar[] = [];
  const pushSpan = (
    id: string,
    label: string,
    from: number | null,
    to: number | null,
    className: string,
    frameId: number | null,
  ) => {
    if (origin == null || from == null || to == null || to < from) return;
    bars.push({
      id,
      label,
      startMs: from - origin,
      durationMs: to - from,
      className,
      frameId,
      kind: "stage",
    });
  };
  pushSpan(
    "stt",
    "STT Finalize",
    turn.milestones.vad_stop,
    turn.milestones.stt_final,
    "lane-stt",
    findFrame(events, turn.turnId, (frame) => frame.category === "stt"),
  );
  pushSpan(
    "llm",
    "LLM 首字",
    turn.milestones.stt_final,
    turn.milestones.llm_first_token,
    "lane-llm",
    findFrame(events, turn.turnId, (frame) => frame.category === "llm"),
  );
  pushSpan(
    "tts",
    "TTS 首包",
    turn.milestones.llm_first_token,
    turn.milestones.tts_first_audio,
    "lane-tts",
    findFrame(events, turn.turnId, (frame) => frame.category === "tts"),
  );
  const syncIds = new Set(nodes.filter((node) => node.role === "sync").map((node) => node.id));
  pushSpan(
    "playback",
    "预缓冲等待",
    turn.milestones.tts_first_audio,
    turn.milestones.playback_start,
    "lane-playback",
    findFrame(
      events,
      turn.turnId,
      (frame) => syncIds.has(frame.source_id) || syncIds.has(frame.dest_id),
    ),
  );

  const nameOf = new Map(nodes.map((node) => [node.id, node.display_name || node.name]));
  const processorDuration = new Map<string, { ms: number; frameId: number | null }>();
  for (const event of events) {
    if (event.type !== "metrics.event") continue;
    if (event.payload.turn_id !== turn.turnId) continue;
    if (event.payload.kind !== "ttfb" && event.payload.kind !== "processing_ms") continue;
    const previous = processorDuration.get(event.payload.processor_id);
    if (!previous || event.payload.value > previous.ms) {
      processorDuration.set(event.payload.processor_id, { ms: event.payload.value, frameId: null });
    }
  }
  for (const [processorId, info] of processorDuration) {
    if (!Number.isFinite(info.ms) || info.ms < 0) continue;
    bars.push({
      id: `proc:${processorId}`,
      label: nameOf.get(processorId) || processorId,
      startMs: 0,
      durationMs: info.ms,
      className: "lane-metric",
      frameId: findFrame(
        events,
        turn.turnId,
        (frame) => frame.source_id === processorId || frame.dest_id === processorId,
      ),
      kind: "processor",
    });
  }

  const pool = bars.some((bar) => bar.kind === "stage") ? bars.filter((bar) => bar.kind === "stage") : bars;
  let bottleneck: WaterfallBar | null = null;
  for (const bar of pool) {
    if (!bottleneck || bar.durationMs > bottleneck.durationMs) bottleneck = bar;
  }
  const total = pool.reduce((sum, bar) => sum + bar.durationMs, 0);
  const axis = bars.reduce((max, bar) => Math.max(max, bar.startMs + bar.durationMs), 0);
  return {
    turn,
    bars,
    bottleneck,
    bottleneckPct: bottleneck && total > 0 ? Math.round((bottleneck.durationMs / total) * 100) : null,
    axisMs: Math.max(axis, 1),
  };
}

export interface CaptionModel {
  interim: string;
  finalText: string;
  llmText: string;
  ttsText: string;
  thinkAlert: boolean;
  reasoningSnippet: string;
  interrupted: boolean;
}

function stringField(value: JsonValue | undefined): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return "";
}

export function buildCaptions(
  events: EventEnvelope[],
  turns: FoldedTurn[],
  selectedTurnId: number | null,
): CaptionModel {
  const turn = activeTurn(turns, selectedTurnId);
  const turnId = turn?.turnId ?? null;
  let interim = "";
  let finalText = "";
  let llmText = "";
  let ttsText = "";
  let reasoningSnippet = "";
  for (const event of events) {
    if (event.type !== "frame.event") continue;
    const frame = event.payload;
    if (turnId != null && frame.turn_id !== turnId) continue;
    const summary = frame.summary;
    if (frame.category === "stt") {
      if (frame.frame_class.toLowerCase().includes("interim")) interim = mergeText(interim, summary);
      else finalText = mergeText(finalText, summary);
    } else if (frame.category === "llm" && frame.first_push) {
      llmText = mergeText(llmText, summary);
    } else if (frame.category === "tts" && frame.first_push && frame.frame_class.toLowerCase().includes("text")) {
      ttsText = mergeText(ttsText, summary);
    }
    for (const [key, value] of Object.entries(frame.fields)) {
      if (!key.toLowerCase().includes("reasoning")) continue;
      const text = stringField(value);
      if (text) reasoningSnippet = text;
    }
  }
  if (turn) {
    if (turn.userInterim) interim = turn.userInterim.length >= interim.length ? turn.userInterim : interim;
    if (turn.userFinal) finalText = turn.userFinal.length >= finalText.length ? turn.userFinal : finalText;
    if (turn.llmText) llmText = turn.llmText.length >= llmText.length ? turn.llmText : llmText;
    if (turn.ttsText) ttsText = turn.ttsText.length >= ttsText.length ? turn.ttsText : ttsText;
  }
  const thinkAlert =
    /<think>/i.test(llmText) ||
    /<think>/i.test(ttsText) ||
    reasoningSnippet.length > 0 ||
    /<think>/i.test(reasoningSnippet);
  return {
    interim: interim === finalText ? "" : interim,
    finalText,
    llmText,
    ttsText,
    thinkAlert,
    reasoningSnippet,
    interrupted: turn?.interrupted ?? false,
  };
}

export interface InspectorRow {
  key: string;
  seq: number;
  monoMs: number;
  category: FrameCategory;
  direction: "downstream" | "upstream";
  firstPush: boolean;
  title: string;
  summary: string;
  waitMs: number | null;
  frameId: number | null;
  sourceId: string;
  destId: string;
  haystack: string;
  payload: FrameEventPayload | EventEnvelope["payload"];
  envelope: EventEnvelope;
}

export function buildInspectorRows(events: EventEnvelope[]): InspectorRow[] {
  const rows: InspectorRow[] = [];
  for (const event of events) {
    if (event.type === "frame.event") {
      const frame = event.payload;
      rows.push({
        key: `e-${event.seq}`,
        seq: event.seq,
        monoMs: event.mono_ms,
        category: frame.category,
        direction: frame.direction,
        firstPush: frame.first_push,
        title: frame.frame_class,
        summary: frame.summary,
        waitMs: frame.queue_wait_ms,
        frameId: frame.frame_id,
        sourceId: frame.source_id,
        destId: frame.dest_id,
        haystack: `${frame.frame_name} ${frame.frame_class} ${frame.summary} ${frame.source_id} ${frame.dest_id} ${frame.frame_id} ${frame.category}`.toLowerCase(),
        payload: frame,
        envelope: event,
      });
    } else if (event.type === "frame.batch") {
      const batch = event.payload;
      const frameId = batch.sample_frame_ids[0] ?? null;
      const summary = `${batch.count} 帧 · rms ${batch.rms.toFixed(2)} · ${batch.total_bytes} B`;
      rows.push({
        key: `b-${event.seq}`,
        seq: event.seq,
        monoMs: event.mono_ms,
        category: batch.category,
        direction: batch.direction,
        firstPush: batch.first_push,
        title: batch.frame_class,
        summary,
        waitMs: null,
        frameId,
        sourceId: batch.source_id,
        destId: batch.dest_id,
        haystack: `${batch.frame_class} ${summary} ${batch.source_id} ${batch.dest_id} ${frameId ?? ""} ${batch.category}`.toLowerCase(),
        payload: batch,
        envelope: event,
      });
    }
  }
  return rows;
}

export function rowVisible(
  row: InspectorRow,
  filter: ObservatoryFilter,
  taxonomy: TaxonomyDocument | null,
  nodeId: string | null,
): boolean {
  if (!isCategoryVisible(filter, taxonomy, row.category)) return false;
  if (filter.direction && row.direction !== filter.direction) return false;
  if (filter.first_push_only && !row.firstPush) return false;
  if (nodeId && row.sourceId !== nodeId && row.destId !== nodeId) return false;
  const query = filter.query.trim().toLowerCase();
  if (query && !row.haystack.includes(query)) return false;
  return true;
}

export function latestErrorFrameId(events: EventEnvelope[], nodeId: string): number | null {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (!event || event.type !== "frame.event") continue;
    const frame = event.payload;
    if (frame.source_id !== nodeId && frame.dest_id !== nodeId) continue;
    if (frame.frame_class.toLowerCase().includes("error")) return frame.frame_id;
  }
  return null;
}

export function hotNodeSet(hops: FrameHop[]): Set<string> {
  const hot = new Set<string>();
  for (const hop of hops) {
    hot.add(hop.source_id);
    hot.add(hop.dest_id);
  }
  return hot;
}

export interface NodePulse {
  emit: boolean;
  vad: boolean;
  shock: boolean;
}

export function nodePulses(events: EventEnvelope[], cursorMs: number): Map<string, NodePulse> {
  const pulses = new Map<string, NodePulse>();
  const touch = (id: string, patch: Partial<NodePulse>) => {
    const prev = pulses.get(id) ?? { emit: false, vad: false, shock: false };
    pulses.set(id, { emit: prev.emit || patch.emit === true, vad: prev.vad || patch.vad === true, shock: prev.shock || patch.shock === true });
  };
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (!event) continue;
    if (cursorMs - event.mono_ms > 700) break;
    if (event.type !== "frame.event" && event.type !== "frame.batch") continue;
    const payload = event.payload;
    const age = cursorMs - event.mono_ms;
    if (payload.first_push && age <= 250) touch(payload.source_id, { emit: true });
    if (payload.category === "vad_turn" && age <= 500) {
      touch(payload.source_id, { vad: true });
      touch(payload.dest_id, { vad: true });
    }
    if (payload.category === "control" && payload.direction === "upstream" && age <= 420) {
      touch(payload.source_id, { shock: true });
      touch(payload.dest_id, { shock: true });
    }
  }
  return pulses;
}

export function displayName(topology: Topology, id: string): string {
  return topology.nodes.find((node) => node.id === id)?.display_name || id;
}
