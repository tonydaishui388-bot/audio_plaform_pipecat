import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { FRAME_RING_CAPACITY, type EventEnvelope, type FrameEventPayload } from "../types/protocol";
import type { ObservatorySocket } from "./useObservatoryStore";
import { projectSnapshot } from "./snapshot";
import {
  ingestStreamMessage,
  selectVisibleFrames,
  setObservatorySocketFactory,
  useObservatoryStore,
} from "./useObservatoryStore";

function frame(seq: number, frameId: number, mono: number, extra: Partial<FrameEventPayload> = {}): EventEnvelope {
  return {
    v: 1,
    type: "frame.event",
    session_id: "sess",
    seq,
    ts_ns: 1,
    mono_ms: mono,
    payload: {
      frame_id: frameId,
      frame_name: `Frame#${frameId}`,
      frame_class: "TextFrame",
      mro: ["TextFrame", "Frame"],
      category: "llm",
      direction: "downstream",
      source_id: "a",
      dest_id: "b",
      first_push: true,
      turn_id: 1,
      pts_ns: null,
      interruptible: true,
      queue_wait_ms: 0.4,
      summary: "token",
      fields: {},
      ...extra,
    },
  };
}

function hello(seq: number, mono: number, nodeId: string): EventEnvelope {
  return {
    v: 1,
    type: "session.hello",
    session_id: "sess",
    seq,
    ts_ns: 1,
    mono_ms: mono,
    payload: {
      bot_name: "bot",
      bot_instance: "local",
      pipeline_name: "pipe",
      tags: {},
      topology: {
        groups: [],
        nodes: [
          {
            id: nodeId,
            name: nodeId,
            display_name: nodeId,
            class_name: "Processor",
            role: "custom",
            is_internal: false,
            group_id: null,
            branch_index: null,
            external_service_id: null,
            meta: {},
          },
        ],
        edges: [],
        external_services: [],
      },
    },
  };
}

class FakeSocket implements ObservatorySocket {
  static last: FakeSocket | null = null;
  sent: string[] = [];
  onopen: ((event?: unknown) => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: ((event?: unknown) => void) | null = null;
  onerror: ((event?: unknown) => void) | null = null;

  constructor(readonly url: string) {
    FakeSocket.last = this;
  }

  send(data: string): void {
    this.sent.push(data);
  }

  close(): void {
    this.onclose?.();
  }

  open(): void {
    this.onopen?.();
  }

  receive(data: unknown): void {
    this.onmessage?.({ data: JSON.stringify(data) });
  }
}

beforeEach(() => {
  useObservatoryStore.getState().reset();
});

afterEach(() => {
  useObservatoryStore.getState().reset();
  setObservatorySocketFactory(null);
  FakeSocket.last = null;
});

describe("环形帧缓冲", () => {
  it("只保留最近 5000 条，并丢掉被淘汰帧的路径索引", () => {
    const store = useObservatoryStore.getState();
    for (let seq = 1; seq <= FRAME_RING_CAPACITY + 1; seq += 1) {
      store.applyEvent(frame(seq, seq, seq));
    }
    const state = useObservatoryStore.getState();
    expect(state.events).toHaveLength(FRAME_RING_CAPACITY);
    expect(state.events[0]?.seq).toBe(2);
    expect(state.events[FRAME_RING_CAPACITY - 1]?.seq).toBe(FRAME_RING_CAPACITY + 1);
    expect(state.frameHops[1]).toBeUndefined();
    expect(state.frameHops[2]).toHaveLength(1);
    expect(state.frameHops[FRAME_RING_CAPACITY + 1]?.[0]?.dest_id).toBe("b");
    expect(state.frameHops).toEqual(projectSnapshot(state.events, state.replay.duration_ms).frameHops);
  });

  it("同一 frame_id 按时间累积多跳", () => {
    const store = useObservatoryStore.getState();
    store.applyEvent(frame(1, 7, 10, { source_id: "a", dest_id: "b", queue_wait_ms: 0.3 }));
    store.applyEvent(frame(2, 7, 12.5, { source_id: "b", dest_id: "c", first_push: false, queue_wait_ms: 1.2 }));
    store.applyEvent(frame(3, 7, 155.3, { source_id: "c", dest_id: "d", first_push: false }));
    const hops = useObservatoryStore.getState().frameHops[7];
    expect(hops?.map((hop) => `${hop.source_id}->${hop.dest_id}`)).toEqual(["a->b", "b->c", "c->d"]);
    expect(hops?.[1]?.mono_ms).toBe(12.5);
    expect(hops?.[0]?.first_push).toBe(true);
    expect(hops?.[2]?.first_push).toBe(false);
  });
});

describe("回放指针", () => {
  it("拖拽、倍速和暂停会重建当时的拓扑与轮次快照", () => {
    const store = useObservatoryStore.getState();
    store.applyEvent(hello(1, 0, "A"));
    store.applyEvent({
      v: 1,
      type: "topology.patch",
      session_id: "sess",
      seq: 2,
      ts_ns: 1,
      mono_ms: 100,
      payload: {
        add_groups: [],
        add_nodes: [
          {
            id: "B",
            name: "B",
            display_name: "B",
            class_name: "Processor",
            role: "llm",
            is_internal: false,
            group_id: null,
            branch_index: null,
            external_service_id: null,
            meta: {},
          },
        ],
        add_edges: [],
        update_nodes: [{ id: "A", status: "active", detail: "" }],
      },
    });
    store.applyEvent({
      v: 1,
      type: "turn.event",
      session_id: "sess",
      seq: 3,
      ts_ns: 1,
      mono_ms: 250,
      payload: {
        turn_id: 1,
        phase: "thinking",
        user_interim: "",
        user_final: "你好",
        llm_text_delta: "好的",
        tts_spoken_delta: "",
        interrupted: false,
        milestones_ms: {
          vad_start: 10,
          vad_stop: 80,
          stt_final: 100,
          llm_first_token: 180,
          tts_first_audio: null,
          playback_start: null,
          turn_end: null,
        },
      },
    });

    store.scrub(50);
    expect(useObservatoryStore.getState().replay.cursor_ms).toBe(50);
    expect(useObservatoryStore.getState().topology.nodes.map((item) => item.id)).toEqual(["A"]);
    expect(useObservatoryStore.getState().turns).toHaveLength(0);
    expect(useObservatoryStore.getState().events).toHaveLength(3);

    store.scrub(100);
    expect(useObservatoryStore.getState().topology.nodes.map((item) => item.id)).toEqual(["A", "B"]);
    expect(useObservatoryStore.getState().nodeStats.A?.status).toBe("active");
    expect(useObservatoryStore.getState().turns).toHaveLength(0);

    store.scrub(250);
    expect(useObservatoryStore.getState().turns[0]?.llm_text_delta).toBe("好的");

    store.scrub(0);
    store.setReplaySpeed(2);
    store.setReplayPlaying(true);
    expect(useObservatoryStore.getState().replay.playing).toBe(true);
    expect(useObservatoryStore.getState().connection).toBe("replay");
    store.tickReplay(50);
    expect(useObservatoryStore.getState().replay.cursor_ms).toBe(100);
    expect(useObservatoryStore.getState().topology.nodes.map((item) => item.id)).toContain("B");
    expect(useObservatoryStore.getState().turns).toHaveLength(0);

    store.setReplayPlaying(false);
    store.tickReplay(80);
    expect(useObservatoryStore.getState().replay.cursor_ms).toBe(100);
    expect(useObservatoryStore.getState().replay.playing).toBe(false);

    store.setReplaySpeed(0.25);
    store.setReplayPlaying(true);
    store.tickReplay(200);
    expect(useObservatoryStore.getState().replay.cursor_ms).toBe(150);

    store.setReplaySpeed(1);
    store.scrub(useObservatoryStore.getState().replay.duration_ms);
    store.setReplayPlaying(true);
    expect(useObservatoryStore.getState().replay.cursor_ms).toBe(0);
    store.tickReplay(10);
    expect(useObservatoryStore.getState().replay.cursor_ms).toBe(10);

    store.scrub(-20);
    expect(useObservatoryStore.getState().replay.cursor_ms).toBe(0);
    store.scrub(99_999);
    expect(useObservatoryStore.getState().replay.cursor_ms).toBe(useObservatoryStore.getState().replay.duration_ms);
  });

  it("暂停时新事件只进环形缓冲，不推动画面指针", () => {
    const store = useObservatoryStore.getState();
    store.setConnection("paused");
    store.applyEvent(hello(1, 0, "A"));
    store.applyEvent({
      v: 1,
      type: "topology.patch",
      session_id: "sess",
      seq: 2,
      ts_ns: 1,
      mono_ms: 100,
      payload: {
        add_groups: [],
        add_nodes: [
          {
            id: "B",
            name: "B",
            display_name: "B",
            class_name: "Processor",
            role: "custom",
            is_internal: false,
            group_id: null,
            branch_index: null,
            external_service_id: null,
            meta: {},
          },
        ],
        add_edges: [],
        update_nodes: [],
      },
    });
    const paused = useObservatoryStore.getState();
    expect(paused.replay.cursor_ms).toBe(0);
    expect(paused.replay.duration_ms).toBe(100);
    expect(paused.events).toHaveLength(2);
    expect(paused.topology.nodes.map((item) => item.id)).toEqual(["A"]);

    store.setConnection("live");
    const live = useObservatoryStore.getState();
    expect(live.replay.cursor_ms).toBe(100);
    expect(live.topology.nodes.map((item) => item.id)).toEqual(["A", "B"]);
  });
});

describe("过滤器与实时流", () => {
  it("默认隐藏 metrics，并支持方向、生产帧和关键词", () => {
    const store = useObservatoryStore.getState();
    store.applyEvent(frame(1, 1, 1, { category: "metrics", summary: "heartbeat", frame_class: "MetricsFrame" }));
    store.applyEvent(frame(2, 2, 2, { category: "stt", summary: "天气", first_push: false, direction: "downstream" }));
    store.applyEvent(
      frame(3, 3, 3, { category: "stt", summary: "hello", first_push: true, direction: "upstream", frame_class: "TranscriptionFrame" }),
    );
    expect(selectVisibleFrames(useObservatoryStore.getState()).map((event) => event.seq)).toEqual([2, 3]);

    store.setFilter({ categories: { metrics: true } });
    expect(selectVisibleFrames(useObservatoryStore.getState()).map((event) => event.seq)).toEqual([1, 2, 3]);

    store.setFilter({ categories: null, direction: "upstream" });
    expect(selectVisibleFrames(useObservatoryStore.getState()).map((event) => event.seq)).toEqual([3]);

    store.setFilter({ direction: null, first_push_only: true });
    expect(selectVisibleFrames(useObservatoryStore.getState()).map((event) => event.seq)).toEqual([3]);

    store.setFilter({ first_push_only: false, query: "天气" });
    expect(selectVisibleFrames(useObservatoryStore.getState()).map((event) => event.seq)).toEqual([2]);
  });

  it("订阅后发送 subscribe，并接收 sync 快照", () => {
    setObservatorySocketFactory((url) => new FakeSocket(url));
    const store = useObservatoryStore.getState();
    store.setStreamUrl("ws://example.test/api/v1/stream");
    store.subscribe("latest", true);
    const socket = FakeSocket.last;
    expect(socket?.url).toBe("ws://example.test/api/v1/stream");
    socket?.open();
    expect(JSON.parse(socket?.sent[0] ?? "{}")).toEqual({
      action: "subscribe",
      session_id: "latest",
      include_history: true,
    });

    ingestStreamMessage({
      type: "stream.sync",
      session: {
        session_id: "sess_sync",
        status: "active",
        bot_name: "bot",
        bot_instance: "local",
        pipeline_name: "pipe",
        tags: { llm_model: "agent" },
        topology: {
          groups: [],
          nodes: [
            {
              id: "proc_stt",
              name: "stt",
              display_name: "STT",
              class_name: "SenseVoiceSTTService",
              role: "stt",
              is_internal: false,
              group_id: null,
              branch_index: null,
              external_service_id: null,
              meta: {},
            },
          ],
          edges: [],
          external_services: [],
        },
      },
      recent_events: [frame(4, 42, 12, { source_id: "proc_stt", dest_id: "proc_llm", summary: "你好" })],
    });
    const state = useObservatoryStore.getState();
    expect(state.sessionId).toBe("sess_sync");
    expect(state.topology.nodes.map((item) => item.id)).toEqual(["proc_stt"]);
    expect(state.frameHops[42]?.[0]?.source_id).toBe("proc_stt");
    expect(state.hello?.tags.llm_model).toBe("agent");
  });
});
