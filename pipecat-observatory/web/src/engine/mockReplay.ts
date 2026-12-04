import {
  GLOBAL_SESSION_ID,
  PROTOCOL_VERSION,
  type EventEnvelope,
  type ExternalService,
  type FrameCategory,
  type FrameDirection,
  type ProcessorRole,
  type ProcessorStatus,
  type ServiceHealthEntry,
  type Topology,
  type TopologyEdge,
  type TopologyGroup,
  type TopologyNode,
  type TurnMilestones,
  type TurnPhase,
  type WidgetSlot,
} from "../types/protocol";

export type DemoTopologyMode = "linear" | "parallel";

export interface DemoScript {
  mode: DemoTopologyMode;
  sessionId: string;
  events: EventEnvelope[];
  durationMs: number;
}

const DURATION_MS = 20_000;

const SERVICES: ExternalService[] = [
  {
    id: "asr-sensevoice",
    label: "ASR SenseVoice",
    protocol: "ws",
    address: "127.0.0.1:8101",
    health_url: "http://127.0.0.1:8101/health",
  },
  {
    id: "llm-agent",
    label: "LLM Agent",
    protocol: "http",
    address: "127.0.0.1:8103",
    health_url: "http://127.0.0.1:8103/health",
  },
  {
    id: "tts-omni",
    label: "TTS Omni",
    protocol: "http",
    address: "127.0.0.1:8091",
    health_url: "http://127.0.0.1:8091/health",
  },
];

export function createDemoScript(mode: DemoTopologyMode = "linear"): DemoScript {
  const sessionId = mode === "parallel" ? "sess_demo_parallel" : "sess_demo_linear";
  const builder = new ScriptBuilder(sessionId);
  const topology = demoTopology(mode);
  builder.hello(topology);
  builder.health(0, "ok", 4.2);
  builder.patch(40, [], [], [], [{ id: "proc_stt", status: "active", detail: "" }]);
  speakTurn(builder, mode, {
    turnId: 1,
    origin: 200,
    user: "明天北京天气怎么样？",
    interim: "明天北京",
    llm: ["明天北京", "晴转多云，", "气温 2 到 8 度。"],
    spoken: ["明天北京", "晴转多云，"],
    interrupt: false,
  });
  builder.health(8_000, "ok", 5.1);
  speakTurn(builder, mode, {
    turnId: 2,
    origin: 8_200,
    user: "需要带伞吗？",
    interim: "需要带伞",
    llm: ["不用带伞，", "空气比较干燥。"],
    spoken: ["不用带伞，"],
    interrupt: false,
  });
  speakTurn(builder, mode, {
    turnId: 3,
    origin: 14_000,
    user: "等一下，改成后天",
    interim: "等一下",
    llm: ["后天北京", "有小雨。"],
    spoken: ["后天"],
    interrupt: true,
  });
  builder.bye(DURATION_MS);
  return { mode, sessionId, events: builder.events, durationMs: DURATION_MS };
}

export function demoTopology(mode: DemoTopologyMode): Topology {
  const parallel = mode === "parallel";
  const group: TopologyGroup = {
    id: "grp_parallel_1",
    label: "ParallelPipeline#0",
    kind: "parallel",
    parent_group_id: null,
  };
  const nodes: TopologyNode[] = [
    node("proc_source", "Pipeline::Source", "Source", "PipelineSource", "internal", true),
    node("proc_in", "SmallWebRTCInputTransport#0", "WebRTC Input", "SmallWebRTCInputTransport", "transport_in", false, {
      sample_rate: 16000,
    }),
    node(
      "proc_stt",
      "SenseVoiceSTTService#0",
      "SenseVoice STT",
      "SenseVoiceSTTService",
      "stt",
      false,
      { protocol: "ws", endpoint: "ws://127.0.0.1:8101" },
      "asr-sensevoice",
    ),
    node("proc_user", "LLMUserAggregator#0", "User Aggregator", "LLMUserAggregator", "aggregator", false),
  ];
  if (parallel) {
    nodes.push(
      node("proc_psrc", "ParallelPipeline::Source", "Parallel Source", "PipelineSource", "internal", true, {}, null, "grp_parallel_1"),
      node(
        "proc_llm",
        "OpenAILLMService#0",
        "LLM Agent",
        "OpenAILLMService",
        "llm",
        false,
        { endpoint: "http://127.0.0.1:8103" },
        "llm-agent",
        "grp_parallel_1",
        0,
      ),
      node(
        "proc_tool",
        "DynamicToolProcessor#0",
        "Tool Branch",
        "DynamicToolProcessor",
        "tool",
        false,
        {},
        null,
        "grp_parallel_1",
        1,
      ),
      node("proc_psink", "ParallelPipeline::Sink", "Parallel Sink", "PipelineSink", "internal", true, {}, null, "grp_parallel_1"),
    );
  } else {
    nodes.push(
      node("proc_llm", "OpenAILLMService#0", "LLM Agent", "OpenAILLMService", "llm", false, { endpoint: "http://127.0.0.1:8103" }, "llm-agent"),
    );
  }
  nodes.push(
    node("proc_tts", "Qwen3OmniTTSService#0", "TTS Omni", "Qwen3OmniTTSService", "tts", false, { endpoint: "http://127.0.0.1:8091" }, "tts-omni"),
    node("proc_sync", "PlaybackSyncProcessor#0", "Playback Sync", "PlaybackSyncProcessor", "sync", false),
    node("proc_out", "SmallWebRTCOutputTransport#0", "WebRTC Output", "SmallWebRTCOutputTransport", "transport_out", false),
    node("proc_asst", "LLMAssistantAggregator#0", "Assistant Aggregator", "LLMAssistantAggregator", "aggregator", false),
    node("proc_sink", "Pipeline::Sink", "Sink", "PipelineSink", "internal", true),
  );
  const links = parallel
    ? [
        ["proc_source", "proc_in"],
        ["proc_in", "proc_stt"],
        ["proc_stt", "proc_user"],
        ["proc_user", "proc_psrc"],
        ["proc_psrc", "proc_llm"],
        ["proc_psrc", "proc_tool"],
        ["proc_llm", "proc_psink"],
        ["proc_tool", "proc_psink"],
        ["proc_psink", "proc_tts"],
        ["proc_tts", "proc_sync"],
        ["proc_sync", "proc_out"],
        ["proc_out", "proc_asst"],
        ["proc_asst", "proc_sink"],
      ]
    : [
        ["proc_source", "proc_in"],
        ["proc_in", "proc_stt"],
        ["proc_stt", "proc_user"],
        ["proc_user", "proc_llm"],
        ["proc_llm", "proc_tts"],
        ["proc_tts", "proc_sync"],
        ["proc_sync", "proc_out"],
        ["proc_out", "proc_asst"],
        ["proc_asst", "proc_sink"],
      ];
  return {
    groups: parallel ? [group] : [],
    nodes,
    edges: links.map(([source, target]) => edge(source ?? "", target ?? "")),
    external_services: SERVICES.map((service) => ({ ...service })),
  };
}

interface TurnPlan {
  turnId: number;
  origin: number;
  user: string;
  interim: string;
  llm: string[];
  spoken: string[];
  interrupt: boolean;
}

function speakTurn(builder: ScriptBuilder, mode: DemoTopologyMode, plan: TurnPlan): void {
  const audioHops = 18;
  for (let index = 0; index < audioHops; index += 1) {
    const rms = pulse(index);
    builder.batch({
      mono: plan.origin + index * 80,
      frameClass: "InputAudioRawFrame",
      category: "audio_in",
      direction: "downstream",
      sourceId: "proc_in",
      destId: "proc_stt",
      firstPush: true,
      turnId: plan.turnId,
      count: 4,
      rms,
      peak: Math.min(1, rms + 0.22),
      frameIdBase: 70_000 + plan.turnId * 1_000 + index * 4,
    });
  }
  const vadAt = plan.origin + 1_500;
  builder.frame({
    mono: vadAt,
    frameId: 80_000 + plan.turnId,
    frameClass: "VADUserStartedSpeakingFrame",
    category: "vad_turn",
    direction: "downstream",
    sourceId: "proc_user",
    destId: mode === "parallel" ? "proc_psrc" : "proc_llm",
    firstPush: true,
    turnId: plan.turnId,
    summary: "user started",
  });
  builder.turn(vadAt + 10, plan.turnId, "user_speaking", {
    user_interim: "",
    user_final: "",
    milestones: { vad_start: vadAt },
  });
  const stopAt = plan.origin + 2_200;
  builder.frame({
    mono: stopAt,
    frameId: 80_100 + plan.turnId,
    frameClass: "VADUserStoppedSpeakingFrame",
    category: "vad_turn",
    direction: "downstream",
    sourceId: "proc_user",
    destId: mode === "parallel" ? "proc_psrc" : "proc_llm",
    firstPush: true,
    turnId: plan.turnId,
    summary: "user stopped",
  });
  builder.turn(stopAt + 8, plan.turnId, "transcribing", {
    milestones: { vad_stop: stopAt },
  });
  const interimAt = stopAt + 80;
  pushDownstream(builder, interimAt, {
    frameId: 81_000 + plan.turnId,
    frameClass: "InterimTranscriptionFrame",
    category: "stt",
    turnId: plan.turnId,
    summary: plan.interim,
    fields: { text: plan.interim },
    hops: transcriptionHops(mode),
  });
  const finalAt = interimAt + 160;
  pushDownstream(builder, finalAt, {
    frameId: 82_000 + plan.turnId,
    frameClass: "TranscriptionFrame",
    category: "stt",
    turnId: plan.turnId,
    summary: plan.user,
    fields: { text: plan.user, language: "zh" },
    hops: transcriptionHops(mode),
  });
  builder.turn(finalAt + 20, plan.turnId, "thinking", {
    user_final: plan.user,
    milestones: { stt_final: finalAt },
  });
  builder.metrics(finalAt + 40, "proc_stt", plan.turnId, "processing_ms", 42.5);
  const llmAt = finalAt + 180;
  builder.metrics(llmAt, "proc_llm", plan.turnId, "ttfb", plan.turnId === 1 ? 215.4 : 168.2);
  builder.turn(llmAt, plan.turnId, "thinking", { milestones: { llm_first_token: llmAt } });
  plan.llm.forEach((chunk, index) => {
    pushDownstream(builder, llmAt + index * 70, {
      frameId: 83_000 + plan.turnId * 20 + index,
      frameClass: "LLMTextFrame",
      category: "llm",
      turnId: plan.turnId,
      summary: chunk,
      fields: { text: chunk },
      hops: llmHops(mode),
    });
    builder.turn(llmAt + index * 70 + 5, plan.turnId, "synthesizing", { llm_text_delta: chunk });
  });
  if (plan.interrupt) {
    interrupt(builder, plan, llmAt + plan.llm.length * 70 + 120);
    return;
  }
  const ttsAt = llmAt + plan.llm.length * 70 + 80;
  builder.frame({
    mono: ttsAt,
    frameId: 84_000 + plan.turnId,
    frameClass: "TTSStartedFrame",
    category: "tts",
    direction: "downstream",
    sourceId: "proc_tts",
    destId: "proc_sync",
    firstPush: true,
    turnId: plan.turnId,
    summary: "tts started",
  });
  builder.metrics(ttsAt + 30, "proc_tts", plan.turnId, "ttfb", 142.8);
  plan.spoken.forEach((chunk, index) => {
    builder.frame({
      mono: ttsAt + 40 + index * 90,
      frameId: 85_000 + plan.turnId * 10 + index,
      frameClass: "TTSTextFrame",
      category: "tts",
      direction: "downstream",
      sourceId: "proc_tts",
      destId: "proc_sync",
      firstPush: true,
      turnId: plan.turnId,
      summary: chunk,
      fields: { text: chunk },
    });
    builder.turn(ttsAt + 46 + index * 90, plan.turnId, "assistant_speaking", { tts_spoken_delta: chunk });
  });
  const audioStart = ttsAt + 60;
  for (let index = 0; index < 16; index += 1) {
    const rms = pulse(index + 2);
    builder.batch({
      mono: audioStart + index * 80,
      frameClass: "TTSAudioRawFrame",
      category: "tts",
      direction: "downstream",
      sourceId: "proc_tts",
      destId: "proc_sync",
      firstPush: true,
      turnId: plan.turnId,
      count: 4,
      rms,
      peak: Math.min(1, rms + 0.18),
      frameIdBase: 90_000 + plan.turnId * 100 + index * 4,
    });
  }
  const levels = [0.12, 0.34, 0.5];
  levels.forEach((level, index) => {
    builder.processor(audioStart + index * 280, level, plan.spoken.join("").length);
  });
  builder.turn(audioStart + 20, plan.turnId, "assistant_speaking", {
    milestones: { tts_first_audio: audioStart, playback_start: audioStart + 500 },
  });
  const end = audioStart + 16 * 80 + 40;
  builder.processor(end, 0, 0);
  builder.turn(end, plan.turnId, "completed", { milestones: { turn_end: end } });
  builder.metrics(end, "proc_out", plan.turnId, "e2e_latency_ms", end - plan.origin);
}

function interrupt(builder: ScriptBuilder, plan: TurnPlan, at: number): void {
  builder.turn(at - 40, plan.turnId, "user_speaking", {
    user_interim: plan.interim,
    milestones: { vad_start: at - 80 },
  });
  const hops: ReadonlyArray<readonly [string, string]> = [
    ["proc_out", "proc_sync"],
    ["proc_sync", "proc_tts"],
    ["proc_tts", "proc_llm"],
    ["proc_llm", "proc_user"],
  ];
  const frameId = 88_000 + plan.turnId;
  hops.forEach(([sourceId, destId], index) => {
    builder.frame({
      mono: at + index * 6,
      frameId,
      frameClass: "InterruptionFrame",
      category: "control",
      direction: "upstream",
      sourceId: sourceId ?? "",
      destId: destId ?? "",
      firstPush: index === 0,
      turnId: plan.turnId,
      summary: "barge-in",
      queueWaitMs: index === 0 ? 0.3 : 4.2,
    });
  });
  builder.processor(at + 30, 0, 0);
  builder.turn(at + 40, plan.turnId, "interrupted", {
    user_final: plan.user,
    interrupted: true,
    milestones: { turn_end: at + 40 },
  });
}

function transcriptionHops(mode: DemoTopologyMode): ReadonlyArray<readonly [string, string]> {
  if (mode === "parallel") return [["proc_stt", "proc_user"], ["proc_user", "proc_psrc"]];
  return [["proc_stt", "proc_user"], ["proc_user", "proc_llm"]];
}

function llmHops(mode: DemoTopologyMode): ReadonlyArray<readonly [string, string]> {
  if (mode === "parallel") return [["proc_llm", "proc_psink"], ["proc_psink", "proc_tts"]];
  return [["proc_llm", "proc_tts"]];
}

function pushDownstream(
  builder: ScriptBuilder,
  mono: number,
  spec: {
    frameId: number;
    frameClass: string;
    category: FrameCategory;
    turnId: number;
    summary: string;
    fields?: Record<string, string>;
    hops: ReadonlyArray<readonly [string, string]>;
  },
): void {
  spec.hops.forEach(([sourceId, destId], index) => {
    builder.frame({
      mono: mono + index * 1.4,
      frameId: spec.frameId,
      frameClass: spec.frameClass,
      category: spec.category,
      direction: "downstream",
      sourceId: sourceId ?? "",
      destId: destId ?? "",
      firstPush: index === 0,
      turnId: spec.turnId,
      summary: spec.summary,
      fields: spec.fields,
      queueWaitMs: index === 0 ? 0.3 : 1.1,
    });
  });
}

function pulse(index: number): number {
  const wave = Math.abs(Math.sin(index * 0.55));
  return Math.round((0.08 + wave * 0.78) * 1000) / 1000;
}

function node(
  id: string,
  name: string,
  displayName: string,
  className: string,
  role: ProcessorRole,
  internal: boolean,
  meta: Record<string, string | number> = {},
  externalServiceId: string | null = null,
  groupId: string | null = null,
  branchIndex: number | null = null,
): TopologyNode {
  return {
    id,
    name,
    display_name: displayName,
    class_name: className,
    role,
    is_internal: internal,
    group_id: groupId,
    branch_index: branchIndex,
    external_service_id: externalServiceId,
    meta,
  };
}

function edge(sourceId: string, targetId: string): TopologyEdge {
  return { id: `edge_${sourceId}_${targetId}`, source_id: sourceId, target_id: targetId, kind: "pipeline" };
}

class ScriptBuilder {
  readonly events: EventEnvelope[] = [];
  private seq = 1;
  private healthSeq = 1;

  constructor(private readonly sessionId: string) {}

  hello(topology: Topology): void {
    this.push("session.hello", 0, {
      bot_name: "audio-platform-bot",
      bot_instance: "127.0.0.1:8104",
      pipeline_name: "SmallWebRTC-Voice-Pipeline",
      tags: { tts_service: "qwen3-omni", llm_model: "agent" },
      topology,
    });
  }

  patch(
    mono: number,
    groups: Topology["groups"],
    nodes: TopologyNode[],
    edges: TopologyEdge[],
    updates: { id: string; status: ProcessorStatus; detail: string }[],
  ): void {
    this.push("topology.patch", mono, {
      add_groups: groups,
      add_nodes: nodes,
      add_edges: edges,
      update_nodes: updates,
    });
  }

  frame(input: {
    mono: number;
    frameId: number;
    frameClass: string;
    category: FrameCategory;
    direction: FrameDirection;
    sourceId: string;
    destId: string;
    firstPush: boolean;
    turnId: number;
    summary: string;
    fields?: Record<string, string>;
    queueWaitMs?: number;
  }): void {
    this.push("frame.event", input.mono, {
      frame_id: input.frameId,
      frame_name: `${input.frameClass}#${input.frameId}`,
      frame_class: input.frameClass,
      mro: [input.frameClass, "Frame"],
      category: input.category,
      direction: input.direction,
      source_id: input.sourceId,
      dest_id: input.destId,
      first_push: input.firstPush,
      turn_id: input.turnId,
      pts_ns: null,
      interruptible: input.category !== "control",
      queue_wait_ms: input.queueWaitMs ?? 0.4,
      summary: input.summary.slice(0, 120),
      fields: input.fields ?? {},
    });
  }

  batch(input: {
    mono: number;
    frameClass: string;
    category: FrameCategory;
    direction: FrameDirection;
    sourceId: string;
    destId: string;
    firstPush: boolean;
    turnId: number;
    count: number;
    rms: number;
    peak: number;
    frameIdBase: number;
  }): void {
    const sampleIds = Array.from({ length: input.count }, (_, index) => input.frameIdBase + index);
    this.push("frame.batch", input.mono, {
      frame_class: input.frameClass,
      category: input.category,
      direction: input.direction,
      source_id: input.sourceId,
      dest_id: input.destId,
      first_push: input.firstPush,
      turn_id: input.turnId,
      window_ms: 80,
      count: input.count,
      sample_rate: input.category === "audio_in" ? 16000 : 24000,
      num_channels: 1,
      total_bytes: input.category === "audio_in" ? 2560 : 3840,
      audio_duration_ms: 80,
      rms: input.rms,
      peak: input.peak,
      sample_frame_ids: sampleIds,
    });
  }

  processor(mono: number, preroll: number, remaining: number): void {
    const widgets: WidgetSlot[] = [
      {
        key: "preroll",
        label: "预缓冲",
        type: "progress_bar",
        value: preroll,
        max: 0.5,
        unit: "s",
        tone: preroll >= 0.5 ? "ok" : preroll > 0 ? "warn" : "neutral",
      },
      {
        key: "remaining_chars",
        label: "待播字幕",
        type: "metric_pill",
        value: remaining,
        unit: "字",
        tone: "info",
      },
    ];
    this.push("processor.state", mono, {
      processor_id: "proc_sync",
      status: preroll > 0 && preroll < 0.5 ? "buffering" : preroll >= 0.5 ? "active" : "idle",
      widgets,
    });
  }

  metrics(
    mono: number,
    processorId: string,
    turnId: number,
    kind: "ttfb" | "processing_ms" | "e2e_latency_ms",
    value: number,
  ): void {
    this.push("metrics.event", mono, {
      processor_id: processorId,
      turn_id: turnId,
      kind,
      value,
      unit: "ms",
      extra: {},
    });
  }

  turn(
    mono: number,
    turnId: number,
    phase: TurnPhase,
    patch: {
      user_interim?: string;
      user_final?: string;
      llm_text_delta?: string;
      tts_spoken_delta?: string;
      interrupted?: boolean;
      milestones?: Partial<TurnMilestones>;
    } = {},
  ): void {
    this.push("turn.event", mono, {
      turn_id: turnId,
      phase,
      user_interim: patch.user_interim ?? "",
      user_final: patch.user_final ?? "",
      llm_text_delta: patch.llm_text_delta ?? "",
      tts_spoken_delta: patch.tts_spoken_delta ?? "",
      interrupted: patch.interrupted ?? phase === "interrupted",
      milestones_ms: {
        vad_start: patch.milestones?.vad_start ?? null,
        vad_stop: patch.milestones?.vad_stop ?? null,
        stt_final: patch.milestones?.stt_final ?? null,
        llm_first_token: patch.milestones?.llm_first_token ?? null,
        tts_first_audio: patch.milestones?.tts_first_audio ?? null,
        playback_start: patch.milestones?.playback_start ?? null,
        turn_end: patch.milestones?.turn_end ?? null,
      },
    });
  }

  health(mono: number, status: ServiceHealthEntry["status"], latency: number): void {
    this.events.push({
      v: PROTOCOL_VERSION,
      type: "service.health",
      session_id: GLOBAL_SESSION_ID,
      seq: this.healthSeq++,
      ts_ns: 1_764_770_000_000_000 + Math.round(mono * 1_000_000),
      mono_ms: mono,
      payload: {
        services: SERVICES.map((service) => ({
          id: service.id,
          label: service.label,
          address: service.address,
          status,
          http_status: status === "ok" ? 200 : 503,
          latency_ms: latency,
          detail: "",
        })),
      },
    });
  }

  bye(mono: number): void {
    this.push("session.bye", mono, {
      reason: "demo_complete",
      duration_ms: mono,
      total_turns: 3,
      total_frames: this.seq,
      dropped_telemetry: 0,
    });
  }

  private push<T extends EventEnvelope["type"]>(
    type: T,
    mono: number,
    payload: Extract<EventEnvelope, { type: T }>["payload"],
  ): void {
    this.events.push({
      v: PROTOCOL_VERSION,
      type,
      session_id: this.sessionId,
      seq: this.seq++,
      ts_ns: 1_764_770_000_000_000 + Math.round(mono * 1_000_000),
      mono_ms: Math.round(mono * 100) / 100,
      payload,
    } as EventEnvelope);
  }
}
