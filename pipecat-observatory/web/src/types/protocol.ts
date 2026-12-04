/**
 * Pipecat Observatory Protocol v1.
 *
 * 与 docs/observatory/01-DATA-CONTRACT-AND-PROTOCOL.md、shared/schema/protocol.v1.json 字段对齐。
 * 禁止改字段名。未知 event.type / widget.type 在运行时降级展示，不要抛错。
 *
 * ts_ns 是 JSON 整数，可能超过 Number.MAX_SAFE_INTEGER。排序和耗时只用 seq 与 mono_ms。
 */

export const PROTOCOL_VERSION = 1 as const;

export const GLOBAL_SESSION_ID = "__global__";

export const API_PATHS = {
  ingest: "/api/v1/ingest",
  stream: "/api/v1/stream",
  sessions: "/api/v1/sessions",
  taxonomy: "/api/v1/taxonomy",
  health: "/api/v1/health",
  demoStart: "/api/v1/demo/start",
} as const;

export function sessionPath(sessionId: string): string {
  return `${API_PATHS.sessions}/${encodeURIComponent(sessionId)}`;
}

export function sessionEventsPath(sessionId: string): string {
  return `${sessionPath(sessionId)}/events`;
}

export function turnAudioPath(sessionId: string, turnId: number, stage: "tts" | "played"): string {
  return `${sessionPath(sessionId)}/turns/${turnId}/audio?stage=${stage}`;
}

export const EVENT_TYPES = [
  "session.hello",
  "topology.patch",
  "frame.event",
  "frame.batch",
  "processor.state",
  "metrics.event",
  "turn.event",
  "service.health",
  "session.bye",
] as const;

export type EventType = (typeof EVENT_TYPES)[number];

export const WIDGET_TYPES = ["progress_bar", "metric_pill", "badge", "sparkline"] as const;

export type WidgetType = (typeof WIDGET_TYPES)[number];

export const FRAME_CATEGORIES = [
  "audio_in",
  "vad_turn",
  "stt",
  "llm",
  "tts",
  "control",
  "metrics",
  "custom",
] as const;

export type FrameCategory = (typeof FRAME_CATEGORIES)[number];

export type FrameDirection = "downstream" | "upstream";

export const PROCESSOR_ROLES = [
  "transport_in",
  "transport_out",
  "stt",
  "vad",
  "aggregator",
  "llm",
  "tts",
  "sync",
  "router",
  "filter",
  "tool",
  "internal",
  "custom",
] as const;

export type ProcessorRole = (typeof PROCESSOR_ROLES)[number];

export type ProcessorStatus = "idle" | "active" | "buffering" | "warn" | "error";

export type WidgetTone = "neutral" | "info" | "ok" | "warn" | "danger";

export const METRIC_KINDS = [
  "setup_ms",
  "ttfb",
  "processing_ms",
  "e2e_latency_ms",
  "llm_tokens",
  "tts_chars",
  "dropped_telemetry",
] as const;

export type MetricKind = (typeof METRIC_KINDS)[number];

export const TURN_PHASES = [
  "user_speaking",
  "transcribing",
  "thinking",
  "synthesizing",
  "assistant_speaking",
  "completed",
  "interrupted",
] as const;

export type TurnPhase = (typeof TURN_PHASES)[number];

export type ServiceHealthStatus = "ok" | "warn" | "error";

export type ServiceProtocol = "ws" | "http" | "sse";

export type EdgeKind = "pipeline" | "dynamic";

export type SessionStatus = "active" | "ended";

export type FrameShape =
  | "ribbon"
  | "diamond"
  | "pill"
  | "comet"
  | "beam"
  | "shockwave"
  | "dot"
  | "hex";

export type JsonPrimitive = string | number | boolean | null;

export type JsonValue = JsonPrimitive | JsonValue[] | { [key: string]: JsonValue };

export interface TopologyGroup {
  id: string;
  label: string;
  kind: "parallel";
  parent_group_id: string | null;
}

export interface TopologyNode {
  id: string;
  name: string;
  display_name: string;
  class_name: string;
  role: ProcessorRole;
  is_internal: boolean;
  group_id: string | null;
  branch_index: number | null;
  external_service_id: string | null;
  meta: Record<string, JsonValue>;
}

export interface TopologyEdge {
  id: string;
  source_id: string;
  target_id: string;
  kind: EdgeKind;
}

export interface ExternalService {
  id: string;
  label: string;
  protocol: ServiceProtocol;
  address: string;
  health_url: string;
}

export interface Topology {
  groups: TopologyGroup[];
  nodes: TopologyNode[];
  edges: TopologyEdge[];
  external_services: ExternalService[];
}

export interface SessionHelloPayload {
  bot_name: string;
  bot_instance: string;
  pipeline_name: string;
  tags: Record<string, string>;
  topology: Topology;
}

export interface TopologyNodeUpdate {
  id: string;
  status: ProcessorStatus;
  detail: string;
}

export interface TopologyPatchPayload {
  add_groups: TopologyGroup[];
  add_nodes: TopologyNode[];
  add_edges: TopologyEdge[];
  update_nodes: TopologyNodeUpdate[];
}

export interface FrameEventPayload {
  frame_id: number;
  frame_name: string;
  frame_class: string;
  mro: string[];
  category: FrameCategory;
  direction: FrameDirection;
  source_id: string;
  dest_id: string;
  first_push: boolean;
  turn_id: number;
  pts_ns: number | null;
  interruptible: boolean;
  queue_wait_ms: number;
  /** 可读预览，截断至 120 字符。 */
  summary: string;
  /** 脱敏后的字段。字符串截断至 512 字符，不含原始音频字节。 */
  fields: Record<string, JsonValue>;
}

export interface FrameBatchPayload {
  frame_class: string;
  category: FrameCategory;
  direction: FrameDirection;
  source_id: string;
  dest_id: string;
  first_push: boolean;
  turn_id: number;
  window_ms: number;
  count: number;
  sample_rate: number;
  num_channels: number;
  total_bytes: number;
  audio_duration_ms: number;
  rms: number;
  peak: number;
  sample_frame_ids: number[];
}

export interface ProgressBarWidget {
  key: string;
  label: string;
  type: "progress_bar";
  value: number;
  max: number;
  unit: string;
  tone: WidgetTone;
}

export interface MetricPillWidget {
  key: string;
  label: string;
  type: "metric_pill";
  value: number;
  unit: string;
  tone: WidgetTone;
}

export interface BadgeWidget {
  key: string;
  label: string;
  type: "badge";
  value: string;
  tone: WidgetTone;
}

export interface SparklineWidget {
  key: string;
  label: string;
  type: "sparkline";
  value: number[];
  unit?: string;
  tone: WidgetTone;
}

/** 协议未声明的 widget。只保证 key / label / type，其余字段原样保留供降级渲染。 */
export interface UnknownWidget {
  key: string;
  label: string;
  type: string;
  value?: JsonValue;
  max?: number;
  unit?: string;
  tone?: WidgetTone;
}

export type Widget = ProgressBarWidget | MetricPillWidget | BadgeWidget | SparklineWidget;

export type WidgetSlot = Widget | UnknownWidget;

export function isKnownWidget(widget: WidgetSlot): widget is Widget {
  return (WIDGET_TYPES as readonly string[]).includes(widget.type);
}

export interface ProcessorStatePayload {
  processor_id: string;
  status: ProcessorStatus;
  widgets: WidgetSlot[];
}

export interface MetricsEventPayload {
  processor_id: string;
  turn_id: number;
  kind: MetricKind;
  value: number;
  unit: string;
  extra: Record<string, JsonValue>;
}

export interface TurnMilestones {
  vad_start: number | null;
  vad_stop: number | null;
  stt_final: number | null;
  llm_first_token: number | null;
  tts_first_audio: number | null;
  playback_start: number | null;
  turn_end: number | null;
}

export interface TurnEventPayload {
  turn_id: number;
  phase: TurnPhase;
  user_interim: string;
  user_final: string;
  llm_text_delta: string;
  tts_spoken_delta: string;
  interrupted: boolean;
  milestones_ms: TurnMilestones;
}

export interface ServiceHealthEntry {
  id: string;
  label: string;
  address: string;
  status: ServiceHealthStatus;
  http_status: number | null;
  latency_ms: number | null;
  detail: string;
}

export interface ServiceHealthPayload {
  services: ServiceHealthEntry[];
}

export interface SessionByePayload {
  reason: string;
  duration_ms: number;
  total_turns: number;
  total_frames: number;
  dropped_telemetry: number;
}

export interface EventPayloadMap {
  "session.hello": SessionHelloPayload;
  "topology.patch": TopologyPatchPayload;
  "frame.event": FrameEventPayload;
  "frame.batch": FrameBatchPayload;
  "processor.state": ProcessorStatePayload;
  "metrics.event": MetricsEventPayload;
  "turn.event": TurnEventPayload;
  "service.health": ServiceHealthPayload;
  "session.bye": SessionByePayload;
}

export interface EventEnvelopeOf<T extends EventType> {
  v: typeof PROTOCOL_VERSION;
  type: T;
  session_id: string;
  seq: number;
  ts_ns: number;
  mono_ms: number;
  payload: EventPayloadMap[T];
}

/** 可按 type 收窄 payload 的判别联合。 */
export type EventEnvelope = {
  [T in EventType]: EventEnvelopeOf<T>;
}[EventType];

export interface StreamSubscribe {
  action: "subscribe";
  /** 具体会话 ID，或 `"latest"`。 */
  session_id: string;
  include_history: boolean;
}

export interface StreamSyncSession extends SessionHelloPayload {
  session_id: string;
  status: SessionStatus;
}

export interface StreamSyncMessage {
  type: "stream.sync";
  session: StreamSyncSession;
  recent_events: EventEnvelope[];
}

export interface TaxonomyCategoryStyle {
  label: string;
  color: string;
  shape: FrameShape;
  default_visible: boolean;
  aggregate_window_ms: number;
}

export interface TaxonomyExactRule {
  match_exact: string[];
  category: FrameCategory;
}

export interface TaxonomyMroRule {
  match_mro: string[];
  category: FrameCategory;
}

export type TaxonomyRule = TaxonomyExactRule | TaxonomyMroRule;

export interface TaxonomyDocument {
  version: typeof PROTOCOL_VERSION;
  categories: Record<FrameCategory, TaxonomyCategoryStyle>;
  rules: TaxonomyRule[];
}

export interface ExternalServiceConfig extends ExternalService {
  bind_role?: ProcessorRole;
}

export interface ExternalServicesFile {
  version: typeof PROTOCOL_VERSION;
  poll_interval_s: number;
  timeout_s: number;
  services: ExternalServiceConfig[];
}

export interface ObservatoryHealth {
  status: "ok";
  active_sessions: number;
}

export interface SessionEventsQuery {
  from_seq?: number;
  limit?: number;
  turn_id?: number;
  categories?: FrameCategory[];
}

export const FRAME_RING_CAPACITY = 5000;

export type ConnectionMode = "live" | "paused" | "replay" | "demo_offline";

export type ReplaySpeed = 0.25 | 0.5 | 1 | 2;

export type LayoutMode = "dag" | "compact";

export interface FrameHop {
  source_id: string;
  dest_id: string;
  direction: FrameDirection;
  first_push: boolean;
  queue_wait_ms: number | null;
  mono_ms: number;
  seq: number;
}

export interface NodeRuntimeStats {
  status: ProcessorStatus;
  in_fps: number;
  out_fps: number;
  ttfb_ms: number | null;
  widgets: WidgetSlot[];
  detail: string | null;
}

export interface ObservatoryFilter {
  /** `null` 表示沿用 taxonomy 各类的 default_visible。 */
  categories: Partial<Record<FrameCategory, boolean>> | null;
  /** `null` 表示下行与上行都显示。 */
  direction: FrameDirection | null;
  first_push_only: boolean;
  query: string;
}

export interface ReplayControllerState {
  playing: boolean;
  speed: ReplaySpeed;
  cursor_ms: number;
  duration_ms: number;
}

/**
 * Track C 的 store 与 Track D 的组件共用这一份状态形状。
 * 这里只定义数据，不包含 WebSocket、布局或粒子逻辑。
 */
export interface ObservatoryStoreState {
  connection: ConnectionMode;
  /** `"latest"` 跟随最新活跃会话。 */
  subscribeSessionId: string;
  sessionId: string | null;
  hello: SessionHelloPayload | null;
  topology: Topology;
  nodeStats: Record<string, NodeRuntimeStats>;
  turns: TurnEventPayload[];
  selectedTurnId: number | null;
  /** 最旧在前，长度不超过 FRAME_RING_CAPACITY。 */
  events: EventEnvelope[];
  selectedFrameId: number | null;
  frameHops: Record<number, FrameHop[]>;
  filter: ObservatoryFilter;
  showInternalNodes: boolean;
  layoutMode: LayoutMode;
  services: ServiceHealthEntry[];
  taxonomy: TaxonomyDocument | null;
  replay: ReplayControllerState;
}

export interface ObservatoryStoreActions {
  subscribe(sessionId: string, includeHistory: boolean): void;
  applyEvent(event: EventEnvelope): void;
  selectFrame(frameId: number | null): void;
  selectTurn(turnId: number | null): void;
  setFilter(patch: Partial<ObservatoryFilter>): void;
  setShowInternalNodes(show: boolean): void;
  setLayoutMode(mode: LayoutMode): void;
  setConnection(mode: ConnectionMode): void;
  setReplayPlaying(playing: boolean): void;
  setReplaySpeed(speed: ReplaySpeed): void;
  scrub(cursorMs: number): void;
  reset(): void;
}

export type ObservatoryStore = ObservatoryStoreState & ObservatoryStoreActions;

export function createInitialObservatoryState(): ObservatoryStoreState {
  return {
    connection: "live",
    subscribeSessionId: "latest",
    sessionId: null,
    hello: null,
    topology: {
      groups: [],
      nodes: [],
      edges: [],
      external_services: [],
    },
    nodeStats: {},
    turns: [],
    selectedTurnId: null,
    events: [],
    selectedFrameId: null,
    frameHops: {},
    filter: {
      categories: null,
      direction: null,
      first_push_only: false,
      query: "",
    },
    showInternalNodes: false,
    layoutMode: "dag",
    services: [],
    taxonomy: null,
    replay: {
      playing: false,
      speed: 1,
      cursor_ms: 0,
      duration_ms: 0,
    },
  };
}

const inputNode = {
  id: "proc_101",
  name: "SmallWebRTCInputTransport#0",
  display_name: "WebRTC Input",
  class_name: "SmallWebRTCInputTransport",
  role: "transport_in",
  is_internal: false,
  group_id: null,
  branch_index: null,
  external_service_id: null,
  meta: { sample_rate: 16000 },
} satisfies TopologyNode;

const sttNode = {
  id: "proc_102",
  name: "SenseVoiceSTTService#0",
  display_name: "SenseVoice STT",
  class_name: "SenseVoiceSTTService",
  role: "stt",
  is_internal: false,
  group_id: null,
  branch_index: null,
  external_service_id: "asr-sensevoice",
  meta: { protocol: "ws", endpoint: "ws://127.0.0.1:8101" },
} satisfies TopologyNode;

export const exampleEvents = {
  sessionHello: {
    v: PROTOCOL_VERSION,
    type: "session.hello",
    session_id: "sess_20261203_a1b2c3",
    seq: 1,
    ts_ns: 1764770000123456800,
    mono_ms: 0,
    payload: {
      bot_name: "audio-platform-bot",
      bot_instance: "192.168.0.108:8104",
      pipeline_name: "SmallWebRTC-Voice-Pipeline",
      tags: {
        tts_service: "qwen3-omni",
        llm_model: "agent",
      },
      topology: {
        groups: [
          {
            id: "grp_parallel_1",
            label: "ParallelPipeline#0",
            kind: "parallel",
            parent_group_id: null,
          },
        ],
        nodes: [inputNode, sttNode],
        edges: [
          {
            id: "edge_101_102",
            source_id: "proc_101",
            target_id: "proc_102",
            kind: "pipeline",
          },
        ],
        external_services: [
          {
            id: "asr-sensevoice",
            label: "ASR SenseVoice",
            protocol: "ws",
            address: "127.0.0.1:8101",
            health_url: "http://127.0.0.1:8101/health",
          },
        ],
      },
    },
  },
  topologyPatch: {
    v: PROTOCOL_VERSION,
    type: "topology.patch",
    session_id: "sess_20261203_a1b2c3",
    seq: 2,
    ts_ns: 1764770000123456800,
    mono_ms: 12.5,
    payload: {
      add_groups: [],
      add_nodes: [
        {
          id: "proc_999",
          name: "DynamicToolProcessor#0",
          display_name: "Dynamic Tool",
          class_name: "DynamicToolProcessor",
          role: "tool",
          is_internal: false,
          group_id: null,
          branch_index: null,
          external_service_id: null,
          meta: {},
        },
      ],
      add_edges: [
        {
          id: "edge_104_999",
          source_id: "proc_104",
          target_id: "proc_999",
          kind: "dynamic",
        },
      ],
      update_nodes: [{ id: "proc_102", status: "error", detail: "WebSocket disconnected" }],
    },
  },
  frameEvent: {
    v: PROTOCOL_VERSION,
    type: "frame.event",
    session_id: "sess_20261203_a1b2c3",
    seq: 42,
    ts_ns: 1764770000123456800,
    mono_ms: 12450.32,
    payload: {
      frame_id: 88421,
      frame_name: "TranscriptionFrame#14",
      frame_class: "TranscriptionFrame",
      mro: ["TranscriptionFrame", "TextFrame", "DataFrame", "Frame"],
      category: "stt",
      direction: "downstream",
      source_id: "proc_102",
      dest_id: "proc_103",
      first_push: true,
      turn_id: 3,
      pts_ns: null,
      interruptible: true,
      queue_wait_ms: 0.42,
      summary: "明天北京天气怎么样？",
      fields: {
        text: "明天北京天气怎么样？",
        language: "zh",
        user_id: "",
        timestamp: "2026-12-03T13:20:01.210Z",
      },
    },
  },
  frameBatch: {
    v: PROTOCOL_VERSION,
    type: "frame.batch",
    session_id: "sess_20261203_a1b2c3",
    seq: 43,
    ts_ns: 1764770000123456800,
    mono_ms: 12480,
    payload: {
      frame_class: "TTSAudioRawFrame",
      category: "tts",
      direction: "downstream",
      source_id: "proc_105",
      dest_id: "proc_106",
      first_push: true,
      turn_id: 3,
      window_ms: 80,
      count: 4,
      sample_rate: 24000,
      num_channels: 1,
      total_bytes: 3840,
      audio_duration_ms: 80,
      rms: 0.284,
      peak: 0.712,
      sample_frame_ids: [90101, 90102, 90103, 90104],
    },
  },
  processorState: {
    v: PROTOCOL_VERSION,
    type: "processor.state",
    session_id: "sess_20261203_a1b2c3",
    seq: 44,
    ts_ns: 1764770000123456800,
    mono_ms: 12510,
    payload: {
      processor_id: "proc_106",
      status: "buffering",
      widgets: [
        {
          key: "preroll",
          label: "预缓冲",
          type: "progress_bar",
          value: 0.34,
          max: 0.5,
          unit: "s",
          tone: "warn",
        },
        {
          key: "remaining_chars",
          label: "待播字幕",
          type: "metric_pill",
          value: 18,
          unit: "字",
          tone: "info",
        },
      ],
    },
  },
  metricsEvent: {
    v: PROTOCOL_VERSION,
    type: "metrics.event",
    session_id: "sess_20261203_a1b2c3",
    seq: 45,
    ts_ns: 1764770000123456800,
    mono_ms: 12265,
    payload: {
      processor_id: "proc_104",
      turn_id: 3,
      kind: "ttfb",
      value: 215.4,
      unit: "ms",
      extra: {
        model: "agent",
        prompt_tokens: 128,
        completion_tokens: 34,
      },
    },
  },
  turnEvent: {
    v: PROTOCOL_VERSION,
    type: "turn.event",
    session_id: "sess_20261203_a1b2c3",
    seq: 46,
    ts_ns: 1764770000123456800,
    mono_ms: 12990,
    payload: {
      turn_id: 3,
      phase: "assistant_speaking",
      user_interim: "",
      user_final: "明天北京天气怎么样？",
      llm_text_delta: "明天北京晴转多云，",
      tts_spoken_delta: "明天北京",
      interrupted: false,
      milestones_ms: {
        vad_start: 10200,
        vad_stop: 11800,
        stt_final: 12050,
        llm_first_token: 12265,
        tts_first_audio: 12490,
        playback_start: 12990,
        turn_end: null,
      },
    },
  },
  serviceHealth: {
    v: PROTOCOL_VERSION,
    type: "service.health",
    session_id: GLOBAL_SESSION_ID,
    seq: 7,
    ts_ns: 1764770000123456800,
    mono_ms: 3000,
    payload: {
      services: [
        {
          id: "asr-sensevoice",
          label: "ASR SenseVoice",
          address: "127.0.0.1:8101",
          status: "ok",
          http_status: 200,
          latency_ms: 4.2,
          detail: "",
        },
      ],
    },
  },
  sessionBye: {
    v: PROTOCOL_VERSION,
    type: "session.bye",
    session_id: "sess_20261203_a1b2c3",
    seq: 1824,
    ts_ns: 1764770000123456800,
    mono_ms: 48320.5,
    payload: {
      reason: "client_disconnected",
      duration_ms: 48320.5,
      total_turns: 4,
      total_frames: 1824,
      dropped_telemetry: 0,
    },
  },
} satisfies Record<string, EventEnvelope>;

export const exampleWidgets = {
  progress_bar: {
    key: "preroll",
    label: "预缓冲",
    type: "progress_bar",
    value: 0.34,
    max: 0.5,
    unit: "s",
    tone: "warn",
  },
  metric_pill: {
    key: "remaining_chars",
    label: "待播字幕",
    type: "metric_pill",
    value: 18,
    unit: "字",
    tone: "info",
  },
  badge: {
    key: "phase",
    label: "阶段",
    type: "badge",
    value: "speaking",
    tone: "ok",
  },
  sparkline: {
    key: "rms",
    label: "RMS",
    type: "sparkline",
    value: [0.12, 0.28, 0.71, 0.24],
    unit: "",
    tone: "info",
  },
} satisfies Record<WidgetType, Widget>;

export const exampleStreamSubscribe = {
  action: "subscribe",
  session_id: "latest",
  include_history: true,
} satisfies StreamSubscribe;

{
  const eventCount: (typeof EVENT_TYPES)["length"] = 9;
  const widgetCount: (typeof WIDGET_TYPES)["length"] = 4;
  void eventCount;
  void widgetCount;
}
