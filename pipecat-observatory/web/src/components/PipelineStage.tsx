import { useEffect, useMemo, useRef, useState } from "react";
import { Crosshair, Eye, EyeOff, Maximize2, Minimize2, Pause, ZoomIn, ZoomOut } from "lucide-react";
import type {
  ConnectionMode,
  EventEnvelope,
  FrameCategory,
  FrameHop,
  FrameShape,
  LayoutMode,
  NodeRuntimeStats,
  ObservatoryFilter,
  ReplaySpeed,
  ServiceHealthEntry,
  TaxonomyDocument,
  Topology,
  TopologyNode,
} from "../types/protocol";
import { FRAME_CATEGORIES, GLOBAL_SESSION_ID } from "../types/protocol";
import { categoryPresentation, isCategoryVisible, listCategories, toggleCategoryFilter } from "./categories";
import { cx, formatRate } from "./format";
import { latestErrorFrameId, nodePulses } from "./model";
import { ProcessorCard } from "./ProcessorCard";
import { collectParticles, drawStage, hitParticle, type DrawnParticle, type StagePalette } from "./stageCanvas";
import { layoutStage } from "./stageLayout";
import { fitView, panBy, screenToWorld, zoomAroundCenter, type ViewTransform } from "./viewMath";

const LATENCY_DANGER_MS = 500;

function sessionPlayhead(events: readonly EventEnvelope[]): number {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (!event || event.session_id === GLOBAL_SESSION_ID || event.type === "service.health") continue;
    return event.mono_ms;
  }
  return 0;
}

export function PipelineStage({
  topology,
  nodeStats,
  events,
  services,
  taxonomy,
  filter,
  showInternalNodes,
  layoutMode,
  selectedFrameId,
  frameHops,
  connection,
  replayPlaying,
  replaySpeed,
  replayCursorMs,
  selectedNodeId,
  stageFocused,
  onFilter,
  onShowInternal,
  onLayoutMode,
  onSelectFrame,
  onSelectNode,
  onToggleFreeze,
  onToggleFocus,
}: {
  topology: Topology;
  nodeStats: Record<string, NodeRuntimeStats>;
  events: EventEnvelope[];
  services: ServiceHealthEntry[];
  taxonomy: TaxonomyDocument | null;
  filter: ObservatoryFilter;
  showInternalNodes: boolean;
  layoutMode: LayoutMode;
  selectedFrameId: number | null;
  frameHops: Record<number, FrameHop[]>;
  connection: ConnectionMode;
  replayPlaying: boolean;
  replaySpeed: ReplaySpeed;
  replayCursorMs: number;
  selectedNodeId: string | null;
  stageFocused: boolean;
  onFilter: (patch: Partial<ObservatoryFilter>) => void;
  onShowInternal: (show: boolean) => void;
  onLayoutMode: (mode: LayoutMode) => void;
  onSelectFrame: (frameId: number | null) => void;
  onSelectNode: (nodeId: string | null) => void;
  onToggleFreeze: () => void;
  onToggleFocus: () => void;
}) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const viewRef = useRef<ViewTransform>({ x: 48, y: 48, k: 1 });
  const [view, setView] = useState<ViewTransform>(viewRef.current);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [collapsed, setCollapsed] = useState<string[]>([]);
  const [animateNodes, setAnimateNodes] = useState(false);
  const drawnRef = useRef<DrawnParticle[]>([]);
  const collapsedSet = useMemo(() => new Set(collapsed), [collapsed]);
  const frozen = connection === "paused" || (connection === "replay" && !replayPlaying);

  const widgetCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const node of topology.nodes) counts[node.id] = nodeStats[node.id]?.widgets.length ?? 0;
    return counts;
  }, [topology.nodes, nodeStats]);

  const layout = useMemo(
    () =>
      layoutStage({
        topology,
        widgetCounts,
        showInternal: showInternalNodes,
        collapsedGroupIds: collapsedSet,
        mode: layoutMode,
        viewportWidth: size.width,
      }),
    [topology, widgetCounts, showInternalNodes, collapsedSet, layoutMode, size.width],
  );

  const nodeById = useMemo(() => new Map(topology.nodes.map((node) => [node.id, node])), [topology.nodes]);
  const serviceById = useMemo(() => {
    const map = new Map(topology.external_services.map((service) => [service.id, service]));
    return map;
  }, [topology.external_services]);
  const healthById = useMemo(() => new Map(services.map((service) => [service.id, service])), [services]);
  const hops = selectedFrameId == null ? [] : (frameHops[selectedFrameId] ?? []);
  const hotNodes = useMemo(() => {
    const hot = new Set<string>();
    for (const hop of hops) {
      hot.add(hop.source_id);
      hot.add(hop.dest_id);
    }
    return hot;
  }, [hops]);
  const membersByGroup = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const node of topology.nodes) {
      if (!node.group_id) continue;
      const list = map.get(node.group_id) ?? [];
      list.push(node.id);
      map.set(node.group_id, list);
    }
    return map;
  }, [topology.nodes]);

  const latestMono = sessionPlayhead(events);
  const sourceCursor = connection === "live" || connection === "demo_offline" ? latestMono : replayCursorMs;
  const anchorRef = useRef({ cursor: Number.NaN, at: 0 });
  if (anchorRef.current.cursor !== sourceCursor) {
    anchorRef.current = { cursor: sourceCursor, at: performance.now() };
  }
  const pulses = nodePulses(events, sourceCursor);
  const shapes = useMemo(() => {
    const map = {} as Record<FrameCategory, FrameShape>;
    for (const category of FRAME_CATEGORIES) map[category] = categoryPresentation(taxonomy, category).shape;
    return map;
  }, [taxonomy]);

  const commitView = (next: ViewTransform) => {
    viewRef.current = next;
    setView(next);
  };

  useEffect(() => {
    const timer = window.setTimeout(() => setAnimateNodes(true), 40);
    return () => window.clearTimeout(timer);
  }, []);

  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    const apply = () => {
      const rect = viewport.getBoundingClientRect();
      const width = Math.round(rect.width);
      const height = Math.round(rect.height);
      setSize((prev) => (prev.width === width && prev.height === height ? prev : { width, height }));
      const canvas = canvasRef.current;
      if (!canvas) return;
      const dpr = window.devicePixelRatio || 1;
      const nextWidth = Math.max(1, Math.round(rect.width * dpr));
      const nextHeight = Math.max(1, Math.round(rect.height * dpr));
      if (canvas.width !== nextWidth) canvas.width = nextWidth;
      if (canvas.height !== nextHeight) canvas.height = nextHeight;
    };
    apply();
    const observer = new ResizeObserver(apply);
    observer.observe(viewport);
    window.addEventListener("resize", apply);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", apply);
    };
  }, []);

  const fitSig = `${layout.nodes.map((node) => node.id).join("|")}|${layout.wrapped}|${showInternalNodes}|${collapsed.join(",")}|${layoutMode}`;
  const fittedRef = useRef("");
  useEffect(() => {
    if (size.width === 0 || size.height === 0) return;
    if (fittedRef.current === fitSig) return;
    fittedRef.current = fitSig;
    commitView(fitView(layout.bounds, size.width, size.height));
  }, [fitSig, layout.bounds, size.width, size.height, layout.wrapped]);

  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const rect = viewport.getBoundingClientRect();
      const current = viewRef.current;
      const sx = event.clientX - rect.left;
      const sy = event.clientY - rect.top;
      const factor = event.deltaY < 0 ? 1.08 : 0.92;
      const wx = (sx - current.x) / current.k;
      const wy = (sy - current.y) / current.k;
      const k = Math.min(2.4, Math.max(0.35, current.k * factor));
      commitView({ k, x: sx - wx * k, y: sy - wy * k });
    };
    viewport.addEventListener("wheel", onWheel, { passive: false });
    return () => viewport.removeEventListener("wheel", onWheel);
  }, []);

  const modelRef = useRef({
    events,
    edges: layout.edges,
    nodes: layout.nodes,
    hiddenIds: layout.hiddenIds,
    filter,
    taxonomy,
    shapes,
    hops,
    selectedFrameId,
    selectedNodeId,
    frozen,
    speed: connection === "replay" ? replaySpeed : 1,
  });
  modelRef.current = {
    events,
    edges: layout.edges,
    nodes: layout.nodes,
    hiddenIds: layout.hiddenIds,
    filter,
    taxonomy,
    shapes,
    hops,
    selectedFrameId,
    selectedNodeId,
    frozen,
    speed: connection === "replay" ? replaySpeed : 1,
  };

  useEffect(() => {
    const canvas = canvasRef.current;
    const viewport = viewportRef.current;
    if (!canvas || !viewport) return;
    const context = canvas.getContext("2d");
    if (!context) return;
    let frame = 0;
    const loop = (now: number) => {
      const model = modelRef.current;
      const cursor = model.frozen ? anchorRef.current.cursor : anchorRef.current.cursor + (now - anchorRef.current.at) * model.speed;
      const palette = readPalette(viewport, model.taxonomy, model.shapes);
      const particles = collectParticles({
        events: model.events,
        edges: model.edges,
        hiddenIds: model.hiddenIds,
        cursorMs: Number.isFinite(cursor) ? cursor : 0,
        filter: model.filter,
        taxonomy: model.taxonomy,
        shapes: model.shapes,
        hops: model.hops,
        selectedFrameId: model.selectedFrameId,
        nodeId: model.selectedNodeId,
      });
      const current = viewRef.current;
      drawnRef.current = drawStage(context, {
        width: canvas.width,
        height: canvas.height,
        dpr: window.devicePixelRatio || 1,
        viewX: current.x,
        viewY: current.y,
        viewK: current.k,
        nodes: model.nodes,
        edges: model.edges,
        particles,
        hops: model.hops,
        hiddenIds: model.hiddenIds,
        selectedFrameId: model.selectedFrameId,
        palette,
      });
      frame = window.requestAnimationFrame(loop);
    };
    frame = window.requestAnimationFrame(loop);
    return () => window.cancelAnimationFrame(frame);
  }, []);

  const onGestureDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    const viewport = viewportRef.current;
    if (!viewport) return;
    const startX = event.clientX;
    const startY = event.clientY;
    const origin = viewRef.current;
    let moved = false;
    const target = event.currentTarget;
    target.setPointerCapture(event.pointerId);
    const move = (ev: PointerEvent) => {
      const dx = ev.clientX - startX;
      const dy = ev.clientY - startY;
      if (Math.hypot(dx, dy) > 3) moved = true;
      commitView(panBy(origin, dx, dy));
    };
    const up = (ev: PointerEvent) => {
      target.removeEventListener("pointermove", move);
      target.removeEventListener("pointerup", up);
      if (moved || !frozen) return;
      const rect = viewport.getBoundingClientRect();
      const world = screenToWorld(viewRef.current, ev.clientX - rect.left, ev.clientY - rect.top);
      const hit = hitParticle(drawnRef.current, world.x, world.y, 14 / viewRef.current.k);
      if (hit != null) onSelectFrame(hit);
    };
    target.addEventListener("pointermove", move);
    target.addEventListener("pointerup", up);
  };

  const categories = listCategories(taxonomy);
  return (
    <div className="stage-viewport" ref={viewportRef}>
      <canvas ref={canvasRef} className="stage-canvas" />
      <div className="stage-gesture" onPointerDown={onGestureDown} />
      <div
        className={cx("stage-world", animateNodes && "can-move")}
        style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.k})` }}
      >
        {layout.groups.map((group) => (
          <div key={group.id} className="group-box" style={{ left: group.x, top: group.y, width: group.w, height: group.h }}>
            <span className="group-label">{group.label}</span>
            <button
              type="button"
              className="group-toggle"
              onClick={() =>
                setCollapsed((current) =>
                  current.includes(group.id) ? current.filter((id) => id !== group.id) : [...current, group.id],
                )
              }
            >
              {group.collapsed ? "展开" : "折叠"}
            </button>
          </div>
        ))}
        {layout.nodes.map((placed) => {
          const node = nodeById.get(placed.id) ?? proxyNode(placed.proxy);
          if (!node) return null;
          const stats = nodeStats[node.id];
          const focused = isHot(placed.id, hotNodes, membersByGroup);
          const pulse = pulses.get(node.id);
          const busy =
            (stats?.in_fps ?? 0) > 0 ||
            (stats?.out_fps ?? 0) > 0 ||
            stats?.status === "active" ||
            stats?.status === "buffering";
          const danger = stats?.status === "error" || (busy && stats?.ttfb_ms != null && stats.ttfb_ms > LATENCY_DANGER_MS);
          const external = node.external_service_id ? serviceById.get(node.external_service_id) : undefined;
          const health = external ? healthById.get(external.id) : undefined;
          return (
            <div
              key={placed.id}
              className={cx(
                "node-anchor",
                pulse?.emit && "is-emitting",
                pulse?.vad && "is-vad",
                !busy && !danger && "is-quiet",
                pulse?.shock && !danger && "is-shock",
              )}
              style={{ left: placed.x, top: placed.y, height: placed.cardH }}
            >
              <ProcessorCard
                node={node}
                stats={stats}
                selected={selectedNodeId === node.id}
                dimmed={selectedFrameId != null && !focused}
                danger={danger}
                onSelect={() => onSelectNode(selectedNodeId === node.id ? null : node.id)}
                onInspectError={() => {
                  const frameId = latestErrorFrameId(events, node.id);
                  if (frameId != null) onSelectFrame(frameId);
                }}
              />
              {external ? (
                <div
                  className="satellite"
                  title={`${external.label} 探活往返 ${health?.latency_ms == null ? "暂无" : `${formatRate(health.latency_ms)} ms`}。这是健康检查耗时，不是模型首包。`}
                >
                  <span className={cx("lamp", health ? `lamp-${health.status}` : "lamp-idle")} />
                  <span className="sat-proto">{external.protocol.toUpperCase()}</span>
                  <span className="sat-label">{external.label}</span>
                  <span className="num">{health?.latency_ms == null ? "—" : `${formatRate(health.latency_ms)}ms`}</span>
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
      <div className="stage-float left">
        <div className="float-card legend">
          <span className="legend-caption">帧筛选</span>
          {categories.map((category) => {
            const on = isCategoryVisible(filter, taxonomy, category.category);
            return (
              <button
                key={category.category}
                type="button"
                className={cx("legend-item", !on && "is-off")}
                aria-pressed={on}
                onClick={() => onFilter(toggleCategoryFilter(filter, taxonomy, category.category))}
              >
                <i className={cx("swatch", category.swatchClass)} style={category.color ? { background: category.color } : undefined} />
                <span>{category.label}</span>
              </button>
            );
          })}
          <button type="button" className="obs-btn" aria-pressed={filter.first_push_only} onClick={() => onFilter({ first_push_only: !filter.first_push_only })}>
            仅看生产帧
          </button>
          <button type="button" className="obs-btn" aria-pressed={showInternalNodes} onClick={() => onShowInternal(!showInternalNodes)}>
            {showInternalNodes ? <Eye size={12} /> : <EyeOff size={12} />}
            内部节点
          </button>
        </div>
      </div>
      <div className="stage-float right">
        <div className="float-card tool-col">
          <button type="button" className="obs-btn icon" aria-label="放大" onClick={() => commitView(zoomAroundCenter(viewRef.current, size.width, size.height, 1.12))}>
            <ZoomIn size={14} />
          </button>
          <button type="button" className="obs-btn icon" aria-label="缩小" onClick={() => commitView(zoomAroundCenter(viewRef.current, size.width, size.height, 0.88))}>
            <ZoomOut size={14} />
          </button>
          <button
            type="button"
            className="obs-btn icon"
            aria-label="自适应居中"
            onClick={() => {
              fittedRef.current = fitSig;
              commitView(fitView(layout.bounds, size.width, size.height));
            }}
          >
            <Crosshair size={14} />
          </button>
          <button type="button" className="obs-btn" aria-pressed={layoutMode === "compact"} onClick={() => onLayoutMode(layoutMode === "compact" ? "dag" : "compact")}>
            {layout.wrapped ? "折返" : "分层"}
          </button>
          <button type="button" className="obs-btn" aria-pressed={frozen} onClick={onToggleFreeze}>
            <Pause size={12} />
            {frozen ? "继续" : "冻结"}
          </button>
          <button type="button" className="obs-btn icon" aria-label={stageFocused ? "还原舞台" : "展开舞台"} onClick={onToggleFocus}>
            {stageFocused ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
          </button>
        </div>
      </div>
      {layout.nodes.length === 0 ? (
        <div className="stage-empty">
          <strong>等待会话拓扑</strong>
          <p>连接 Bot 或切到 DEMO 后，处理器会按真实连线自动铺开。</p>
        </div>
      ) : null}
    </div>
  );
}

function proxyNode(proxy: { groupId: string; label: string; count: number } | null): TopologyNode | null {
  if (!proxy) return null;
  return {
    id: `group:${proxy.groupId}`,
    name: `${proxy.count} 条分支`,
    display_name: proxy.label,
    class_name: proxy.groupId,
    role: "router",
    is_internal: false,
    group_id: proxy.groupId,
    branch_index: 0,
    external_service_id: null,
    meta: {},
  };
}

function isHot(id: string, hot: Set<string>, membersByGroup: Map<string, string[]>): boolean {
  if (hot.has(id)) return true;
  if (!id.startsWith("group:")) return false;
  const members = membersByGroup.get(id.slice("group:".length)) ?? [];
  return members.some((member) => hot.has(member));
}

function readPalette(
  element: HTMLElement,
  taxonomy: TaxonomyDocument | null,
  shapes: Record<FrameCategory, FrameShape>,
): StagePalette {
  const style = getComputedStyle(element);
  const pick = (name: string) => style.getPropertyValue(name).trim();
  const categories = {} as Record<FrameCategory, string>;
  for (const category of FRAME_CATEGORIES) {
    const remote = taxonomy?.categories[category]?.color;
    categories[category] = remote || pick(`--cat-${category.replaceAll("_", "-")}`);
  }
  return {
    down: pick("--track-down"),
    up: pick("--track-up"),
    danger: pick("--status-danger"),
    text: pick("--text-primary"),
    canvas: pick("--bg-canvas"),
    categories,
    shapes,
  };
}
