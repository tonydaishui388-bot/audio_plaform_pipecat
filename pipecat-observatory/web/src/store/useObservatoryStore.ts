import { create } from "zustand";
import { createDemoScript, type DemoTopologyMode } from "../engine/mockReplay";
import {
  API_PATHS,
  EVENT_TYPES,
  FRAME_RING_CAPACITY,
  GLOBAL_SESSION_ID,
  createInitialObservatoryState,
  type ConnectionMode,
  type EventEnvelope,
  type LayoutMode,
  type ObservatoryFilter,
  type ObservatoryStore,
  type ReplayControllerState,
  type ReplaySpeed,
  type ExternalService,
  type StreamSubscribe,
  type StreamSyncMessage,
  type TaxonomyDocument,
  type TopologyEdge,
  type TopologyGroup,
  type TopologyNode,
} from "../types/protocol";
import {
  appendRing,
  extendPresented,
  presentedFromState,
  projectSnapshot,
  pruneHops,
  ringDurationMs,
  selectVisibleFrames as filterFrames,
} from "./snapshot";

export interface ObservatorySocket {
  send(data: string): void;
  close(): void;
  onopen: ((event?: unknown) => void) | null;
  onmessage: ((event: { data: unknown }) => void) | null;
  onclose: ((event?: unknown) => void) | null;
  onerror: ((event?: unknown) => void) | null;
}

export interface ObservatoryEngineActions {
  setTaxonomy(taxonomy: TaxonomyDocument | null): void;
  setStreamUrl(url: string): void;
  /** 回放时钟前进一步。elapsed 是墙钟毫秒，实际指针增量 = elapsed × speed。 */
  tickReplay(elapsedWallMs: number): void;
  loadOfflineDemo(mode: DemoTopologyMode): void;
  disconnect(): void;
}

export type ObservatoryEngineStore = ObservatoryStore &
  ObservatoryEngineActions & {
    streamUrl: string;
  };

const REPLAY_SPEEDS: readonly ReplaySpeed[] = [0.25, 0.5, 1, 2];

export function defaultStreamUrl(): string {
  if (typeof location !== "undefined" && location.hostname) {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${location.host}${API_PATHS.stream}`;
  }
  return `ws://127.0.0.1:8200${API_PATHS.stream}`;
}

function browserSocket(url: string): ObservatorySocket {
  const native = new WebSocket(url);
  const socket: ObservatorySocket = {
    send(data) {
      native.send(data);
    },
    close() {
      native.close();
    },
    onopen: null,
    onmessage: null,
    onclose: null,
    onerror: null,
  };
  native.onopen = () => socket.onopen?.();
  native.onmessage = (event) => socket.onmessage?.({ data: event.data });
  native.onclose = () => socket.onclose?.();
  native.onerror = () => socket.onerror?.();
  return socket;
}

let socketFactory: (url: string) => ObservatorySocket = browserSocket;

/** 测试或自定义传输可替换 WebSocket。传入 null 恢复浏览器实现。 */
export function setObservatorySocketFactory(factory: ((url: string) => ObservatorySocket) | null): void {
  socketFactory = factory ?? browserSocket;
}

interface SocketLink {
  socket: ObservatorySocket | null;
  attempt: number;
  timer: ReturnType<typeof setTimeout> | null;
  closedByUser: boolean;
  includeHistory: boolean;
  subscribed: boolean;
}

const link: SocketLink = {
  socket: null,
  attempt: 0,
  timer: null,
  closedByUser: true,
  includeHistory: true,
  subscribed: false,
};

let replayTimer: ReturnType<typeof setInterval> | null = null;
let lastTickAt = 0;

function clamp(value: number, min: number, max: number): number {
  if (Number.isNaN(value)) return min;
  if (value < min) return min;
  if (value > max) return max;
  return value;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isEventType(value: string): value is EventEnvelope["type"] {
  return (EVENT_TYPES as readonly string[]).includes(value);
}

function isEnvelope(value: unknown): value is EventEnvelope {
  if (!isRecord(value)) return false;
  if (value.v !== 1 || typeof value.type !== "string" || !isEventType(value.type)) return false;
  if (typeof value.session_id !== "string" || typeof value.seq !== "number") return false;
  if (typeof value.mono_ms !== "number" || !isRecord(value.payload)) return false;
  return true;
}

export function selectVisibleFrames(state: Pick<ObservatoryEngineStore, "events" | "filter" | "taxonomy" | "replay">): EventEnvelope[] {
  return filterFrames(state.events, state.filter, state.taxonomy, state.replay.cursor_ms);
}

let liveStamps: { id: string; dir: "in" | "out"; t: number; n: number }[] = [];

function presentedPatch(events: EventEnvelope[], cursorMs: number, replayPatch?: Partial<ReplayControllerState>) {
  const duration = ringDurationMs(events);
  const cursor = clamp(Number.isFinite(cursorMs) ? cursorMs : duration, 0, duration);
  const presented = projectSnapshot(events, cursor);
  const replay: ReplayControllerState = {
    ...useObservatoryStore.getState().replay,
    ...replayPatch,
    cursor_ms: cursor,
    duration_ms: duration,
  };
  return {
    events,
    sessionId: presented.sessionId,
    hello: presented.hello,
    topology: presented.topology,
    nodeStats: presented.nodeStats,
    turns: presented.turns,
    frameHops: presented.frameHops,
    services: presented.services,
    replay,
  };
}

function clearReconnect(): void {
  if (link.timer != null) {
    clearTimeout(link.timer);
    link.timer = null;
  }
}

function closeSocket(): void {
  clearReconnect();
  const socket = link.socket;
  link.socket = null;
  if (!socket) return;
  socket.onopen = null;
  socket.onmessage = null;
  socket.onerror = null;
  socket.onclose = null;
  socket.close();
}

function stopClock(): void {
  if (replayTimer != null) {
    clearInterval(replayTimer);
    replayTimer = null;
  }
}

function startClock(): void {
  stopClock();
  if (typeof window === "undefined") return;
  lastTickAt = performance.now();
  replayTimer = window.setInterval(() => {
    const now = performance.now();
    const elapsed = now - lastTickAt;
    lastTickAt = now;
    useObservatoryStore.getState().tickReplay(elapsed);
  }, 50);
}

function scheduleReconnect(): void {
  if (link.timer != null || link.closedByUser || !link.subscribed) return;
  const delay = Math.min(10_000, 500 * 2 ** link.attempt);
  link.attempt += 1;
  link.timer = setTimeout(() => {
    link.timer = null;
    openSocket();
  }, delay);
}

function openSocket(): void {
  if (!link.subscribed || link.closedByUser) return;
  const url = useObservatoryStore.getState().streamUrl;
  let socket: ObservatorySocket;
  try {
    socket = socketFactory(url);
  } catch {
    scheduleReconnect();
    return;
  }
  link.socket = socket;
  socket.onopen = () => {
    link.attempt = 0;
    const state = useObservatoryStore.getState();
    const message: StreamSubscribe = {
      action: "subscribe",
      session_id: state.subscribeSessionId,
      include_history: link.includeHistory,
    };
    socket.send(JSON.stringify(message));
  };
  socket.onmessage = (event) => {
    const raw = event.data;
    if (typeof raw !== "string" || raw.length === 0) return;
    try {
      ingestStreamMessage(JSON.parse(raw) as unknown);
    } catch {
      return;
    }
  };
  socket.onerror = () => undefined;
  socket.onclose = () => {
    if (link.socket !== socket) return;
    link.socket = null;
    if (!link.closedByUser && useObservatoryStore.getState().connection !== "demo_offline") {
      scheduleReconnect();
    }
  };
}

function acceptsSession(event: EventEnvelope): boolean {
  if (event.type === "service.health" || event.session_id === GLOBAL_SESSION_ID) return true;
  const state = useObservatoryStore.getState();
  if (state.subscribeSessionId === "latest") return true;
  if (event.session_id === state.subscribeSessionId) return true;
  return state.sessionId != null && event.session_id === state.sessionId;
}

function asArray<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : [];
}

function stringRecord(value: unknown): Record<string, string> {
  if (!isRecord(value)) return {};
  const out: Record<string, string> = {};
  for (const [key, item] of Object.entries(value)) {
    if (typeof item === "string") out[key] = item;
  }
  return out;
}

function applySync(message: StreamSyncMessage): void {
  const session = message.session;
  const topology: Record<string, unknown> = isRecord(session.topology) ? session.topology : {};
  const recent = asArray<unknown>(message.recent_events).filter(isEnvelope);
  const hasHello = recent.some((event) => event.type === "session.hello" && event.session_id === session.session_id);
  let events: EventEnvelope[] = [];
  if (!hasHello && typeof session.session_id === "string") {
    events = appendRing(events, {
      v: 1,
      type: "session.hello",
      session_id: session.session_id,
      seq: 0,
      ts_ns: 0,
      mono_ms: 0,
      payload: {
        bot_name: typeof session.bot_name === "string" ? session.bot_name : "",
        bot_instance: typeof session.bot_instance === "string" ? session.bot_instance : "",
        pipeline_name: typeof session.pipeline_name === "string" ? session.pipeline_name : "",
        tags: stringRecord(session.tags),
        topology: {
          groups: asArray<TopologyGroup>(topology.groups),
          nodes: asArray<TopologyNode>(topology.nodes),
          edges: asArray<TopologyEdge>(topology.edges),
          external_services: asArray<ExternalService>(topology.external_services),
        },
      },
    });
  }
  for (const event of recent) events = appendRing(events, event);
  const state = useObservatoryStore.getState();
  const cursor = state.connection === "live" ? Number.POSITIVE_INFINITY : state.replay.cursor_ms;
  useObservatoryStore.setState({
    subscribeSessionId: state.subscribeSessionId === "latest" ? "latest" : session.session_id || state.subscribeSessionId,
    ...presentedPatch(events, cursor),
  });
}

/** 解析 `/api/v1/stream` 的一条服务端消息：同步快照或事件信封。 */
export function ingestStreamMessage(message: unknown): void {
  if (!isRecord(message)) return;
  if (message.type === "stream.sync") {
    applySync(message as unknown as StreamSyncMessage);
    return;
  }
  if (!isEnvelope(message)) return;
  useObservatoryStore.getState().applyEvent(message);
}

export const useObservatoryStore = create<ObservatoryEngineStore>((set, get) => ({
  ...createInitialObservatoryState(),
  streamUrl: defaultStreamUrl(),

  subscribe(sessionId, includeHistory) {
    link.subscribed = true;
    link.closedByUser = false;
    link.includeHistory = includeHistory;
    link.attempt = 0;
    const connection: ConnectionMode = get().connection === "demo_offline" ? "live" : get().connection;
    set({ subscribeSessionId: sessionId, connection });
    closeSocket();
    link.closedByUser = false;
    openSocket();
  },

  applyEvent(event) {
    if (!isEnvelope(event) || !acceptsSession(event)) return;
    const state = get();
    const replaceSession =
      event.type === "session.hello" && state.sessionId != null && event.session_id !== state.sessionId;
    const base = replaceSession ? [] : state.events;
    const events = appendRing(base, event);
    if (events === base) return;
    const live = state.connection === "live" || state.connection === "demo_offline";
    const knownSession = state.sessionId != null && !replaceSession && event.type !== "session.hello";
    if (replaceSession || event.type === "session.hello") liveStamps = [];
    if (!live || !knownSession) {
      const cursor = live ? Number.POSITIVE_INFINITY : state.replay.cursor_ms;
      set(presentedPatch(events, cursor));
      return;
    }
    const cursor = Math.max(event.mono_ms, state.replay.duration_ms);
    const presented = extendPresented(presentedFromState(state), event, liveStamps, cursor);
    const frameHops = base.length >= FRAME_RING_CAPACITY ? pruneHops(presented.frameHops, events) : presented.frameHops;
    set({
      events,
      sessionId: presented.sessionId,
      hello: presented.hello,
      topology: presented.topology,
      nodeStats: presented.nodeStats,
      turns: presented.turns,
      frameHops,
      services: presented.services,
      replay: {
        ...state.replay,
        cursor_ms: cursor,
        duration_ms: Math.max(state.replay.duration_ms, ringDurationMs(events)),
      },
    });
  },

  selectFrame(frameId) {
    set({ selectedFrameId: frameId });
  },

  selectTurn(turnId) {
    set({ selectedTurnId: turnId });
  },

  setFilter(patch: Partial<ObservatoryFilter>) {
    set({ filter: { ...get().filter, ...patch } });
  },

  setShowInternalNodes(show) {
    set({ showInternalNodes: show });
  },

  setLayoutMode(mode: LayoutMode) {
    set({ layoutMode: mode });
  },

  setConnection(mode) {
    if (mode === "paused") {
      stopClock();
      set({ connection: "paused", replay: { ...get().replay, playing: false } });
      return;
    }
    if (mode === "live") {
      stopClock();
      const events = get().events;
      set({ connection: "live", ...presentedPatch(events, Number.POSITIVE_INFINITY, { playing: false }) });
      if (link.subscribed) {
        link.closedByUser = false;
        if (!link.socket) openSocket();
      }
      return;
    }
    if (mode === "demo_offline") {
      link.subscribed = false;
      link.closedByUser = true;
      closeSocket();
      stopClock();
      set({ connection: "demo_offline", replay: { ...get().replay, playing: false } });
      return;
    }
    set({ connection: "replay" });
  },

  setReplayPlaying(playing) {
    if (!playing) {
      stopClock();
      set({ replay: { ...get().replay, playing: false } });
      return;
    }
    const state = get();
    if (state.replay.duration_ms <= 0) {
      set({ replay: { ...state.replay, playing: false } });
      return;
    }
    const restart = state.replay.cursor_ms >= state.replay.duration_ms - 0.01;
    const cursor = restart ? 0 : state.replay.cursor_ms;
    const connection: ConnectionMode = state.connection === "live" ? "replay" : state.connection;
    set({ connection, ...presentedPatch(state.events, cursor, { playing: true }) });
    startClock();
  },

  setReplaySpeed(speed) {
    if (!REPLAY_SPEEDS.includes(speed)) return;
    set({ replay: { ...get().replay, speed } });
  },

  scrub(cursorMs) {
    const state = get();
    set(presentedPatch(state.events, cursorMs));
  },

  tickReplay(elapsedWallMs) {
    const state = get();
    if (!state.replay.playing || !Number.isFinite(elapsedWallMs) || elapsedWallMs <= 0) return;
    const next = Math.min(state.replay.duration_ms, state.replay.cursor_ms + elapsedWallMs * state.replay.speed);
    const playing = next < state.replay.duration_ms - 1e-6;
    const crossed = state.events.some(
      (event) => event.mono_ms > state.replay.cursor_ms + 1e-9 && event.mono_ms <= next + 1e-9,
    );
    if (!crossed) {
      set({ replay: { ...state.replay, cursor_ms: next, playing } });
    } else {
      set(presentedPatch(state.events, next, { playing }));
    }
    if (!playing) stopClock();
  },

  setTaxonomy(taxonomy) {
    set({ taxonomy });
  },

  setStreamUrl(url) {
    set({ streamUrl: url });
    if (!link.subscribed || link.closedByUser) return;
    closeSocket();
    link.closedByUser = false;
    openSocket();
  },

  loadOfflineDemo(mode) {
    link.subscribed = false;
    link.closedByUser = true;
    closeSocket();
    stopClock();
    liveStamps = [];
    const script = createDemoScript(mode);
    let events: EventEnvelope[] = [];
    for (const event of script.events) events = appendRing(events, event);
    const keep = get();
    const duration = Math.max(script.durationMs, ringDurationMs(events));
    const presented = projectSnapshot(events, 0);
    set({
      ...createInitialObservatoryState(),
      streamUrl: keep.streamUrl,
      filter: keep.filter,
      showInternalNodes: keep.showInternalNodes,
      layoutMode: keep.layoutMode,
      taxonomy: keep.taxonomy,
      connection: "demo_offline",
      events,
      replay: { playing: false, speed: 1, cursor_ms: 0, duration_ms: duration },
      sessionId: presented.sessionId,
      hello: presented.hello,
      topology: presented.topology,
      nodeStats: presented.nodeStats,
      turns: presented.turns,
      frameHops: presented.frameHops,
      services: presented.services,
    });
  },

  disconnect() {
    link.subscribed = false;
    link.closedByUser = true;
    closeSocket();
  },

  reset() {
    link.subscribed = false;
    link.closedByUser = true;
    link.attempt = 0;
    link.includeHistory = true;
    closeSocket();
    stopClock();
    liveStamps = [];
    set({ ...createInitialObservatoryState(), streamUrl: defaultStreamUrl() });
  },
}));
