import dagre from "dagre";
import type { EdgeKind, LayoutMode, Topology, TopologyEdge, TopologyGroup, TopologyNode } from "../types/protocol";
import {
  arrowHead,
  dedupePoints,
  offsetPolyline,
  pointAt,
  sampleRounded,
  toSvgPath,
  type ArrowHead,
  type Point,
} from "./geometry";

/** 处理器卡片标准宽。高度随 Widget 增长，默认取规范最小高度。 */
export const NODE_WIDTH = 216;
export const NODE_HEIGHT = 118;
/** 水平节点间距，留给双轨粒子。 */
export const RANK_GAP = 76;
/** 并行分支垂直间距。 */
export const BRANCH_GAP = 44;
/** 上轨与下轨中心距。 */
export const TRACK_SEPARATION = 10;
export const CORNER_RADIUS = 12;
export const CANVAS_MARGIN = 48;
export const LAYOUT_TRANSITION_MS = 300;
export const SNAKE_ROW_GAP = 64;
/** 线性长链达到该层数时，即使未开紧凑模式也折成两行。 */
export const WRAP_RANK_THRESHOLD = 12;
const GROUP_PAD_X = 16;
const GROUP_PAD_Y = 16;
const GROUP_PAD_TOP = 28;
const TRACK_OFFSET = TRACK_SEPARATION / 2;

export interface LayoutRequest {
  nodes: readonly TopologyNode[];
  edges: readonly TopologyEdge[];
  groups: readonly TopologyGroup[];
  showInternal: boolean;
  layoutMode: LayoutMode;
  /** 舞台可用宽度。超出后即使节点少于 12 个也会蛇形折返。 */
  viewportWidth?: number;
  collapsedGroupIds?: readonly string[];
  nodeHeights?: Readonly<Record<string, number>>;
}

export interface LayoutNodeBox {
  id: string;
  x: number;
  y: number;
  width: number;
  height: number;
  row: number;
  flow: "ltr" | "rtl";
  visible: boolean;
  /** 折叠后的 ParallelPipeline 代理卡片。 */
  proxy: boolean;
  groupId: string | null;
}

export interface TrackGeometry {
  points: Point[];
  /** 圆角折线 SVG，半径 12px。 */
  d: string;
  samples: Point[];
  labelAnchor: Point;
  arrow: ArrowHead | null;
}

export interface LayoutEdgeGeometry {
  id: string;
  sourceId: string;
  targetId: string;
  kind: EdgeKind | "virtual";
  virtual: boolean;
  /** 被折叠穿透的内部节点，沿下游方向排列。 */
  viaNodeIds: string[];
  downstreamPath: TrackGeometry;
  upstreamPath: TrackGeometry;
}

export interface LayoutGroupBox {
  id: string;
  label: string;
  x: number;
  y: number;
  width: number;
  height: number;
  collapsed: boolean;
  branchCount: number;
}

export interface LayoutResult {
  nodes: LayoutNodeBox[];
  edges: LayoutEdgeGeometry[];
  groups: LayoutGroupBox[];
  width: number;
  height: number;
  wrapped: boolean;
  transitionMs: number;
}

interface LogicalEdge {
  id: string;
  sourceId: string;
  targetId: string;
  kind: EdgeKind | "virtual";
  virtual: boolean;
  viaNodeIds: string[];
}

interface GraphNode {
  id: string;
  width: number;
  height: number;
  groupId: string | null;
  proxy: boolean;
}

export function layoutTopology(input: LayoutRequest): LayoutResult {
  const collapsed = collapsedClosure(input.groups, input.collapsedGroupIds ?? []);
  const nodeById = new Map(input.nodes.map((node) => [node.id, node]));
  const proxyFor = new Map<string, string>();
  for (const node of input.nodes) {
    const proxy = collapsedProxyFor(node, input.groups, collapsed);
    if (proxy) proxyFor.set(node.id, proxy);
  }

  const hidden = new Set<string>();
  if (!input.showInternal) {
    for (const node of input.nodes) {
      if (node.is_internal && !proxyFor.has(node.id)) hidden.add(node.id);
    }
  }

  const graphNodes = new Map<string, GraphNode>();
  for (const node of input.nodes) {
    if (proxyFor.has(node.id) || hidden.has(node.id)) continue;
    graphNodes.set(node.id, {
      id: node.id,
      width: NODE_WIDTH,
      height: input.nodeHeights?.[node.id] ?? NODE_HEIGHT,
      groupId: node.group_id,
      proxy: false,
    });
  }
  for (const groupId of collapsed) {
    const id = proxyNodeId(groupId);
    if (graphNodes.has(id)) continue;
    graphNodes.set(id, {
      id,
      width: NODE_WIDTH,
      height: NODE_HEIGHT,
      groupId,
      proxy: true,
    });
  }

  const rewritten = rewriteEdges(input.edges, proxyFor);
  const logical = bypassHidden(rewritten, hidden).filter((edge) => {
    return edge.sourceId !== edge.targetId && graphNodes.has(edge.sourceId) && graphNodes.has(edge.targetId);
  });

  const placed = placeWithDagre([...graphNodes.values()], logical);
  const wrapped = applySnakeIfNeeded(placed, input.layoutMode, input.viewportWidth);
  enforceBranchLanes(placed, nodeById);

  const boxes = new Map(placed.map((node) => [node.id, node]));
  const edges = routeEdges(logical, boxes);
  const hiddenBoxes = input.nodes
    .filter((node) => !boxes.has(node.id))
    .map((node) => hiddenBox(node));
  const nodes = [...placed, ...hiddenBoxes];
  const groups = measureGroups(input.groups, input.nodes, nodes, collapsed);
  const bounds = measureBounds(nodes, groups, edges);
  return {
    nodes,
    edges,
    groups,
    width: bounds.width,
    height: bounds.height,
    wrapped,
    transitionMs: LAYOUT_TRANSITION_MS,
  };
}

/** 与 `layoutTopology` 相同，方便按文档里的 layoutEngine 名称调用。 */
export function layoutGraph(input: LayoutRequest): LayoutResult {
  return layoutTopology(input);
}

export function proxyNodeId(groupId: string): string {
  return `group:${groupId}`;
}

function collapsedClosure(groups: readonly TopologyGroup[], collapsedIds: readonly string[]): Set<string> {
  const children = new Map<string, string[]>();
  for (const group of groups) {
    if (!group.parent_group_id) continue;
    const list = children.get(group.parent_group_id) ?? [];
    list.push(group.id);
    children.set(group.parent_group_id, list);
  }
  const closed = new Set<string>();
  const stack = [...collapsedIds];
  while (stack.length > 0) {
    const id = stack.pop();
    if (!id || closed.has(id)) continue;
    closed.add(id);
    for (const child of children.get(id) ?? []) stack.push(child);
  }
  return closed;
}

function groupChain(node: TopologyNode, groups: readonly TopologyGroup[]): string[] {
  const byId = new Map(groups.map((group) => [group.id, group]));
  const chain: string[] = [];
  let current = node.group_id;
  const seen = new Set<string>();
  while (current && !seen.has(current)) {
    seen.add(current);
    chain.push(current);
    current = byId.get(current)?.parent_group_id ?? null;
  }
  return chain;
}

function collapsedProxyFor(
  node: TopologyNode,
  groups: readonly TopologyGroup[],
  collapsed: ReadonlySet<string>,
): string | null {
  let chosen: string | null = null;
  for (const groupId of groupChain(node, groups)) {
    if (collapsed.has(groupId)) chosen = groupId;
  }
  return chosen ? proxyNodeId(chosen) : null;
}

function rewriteEdges(edges: readonly TopologyEdge[], proxyFor: ReadonlyMap<string, string>): LogicalEdge[] {
  const logical: LogicalEdge[] = [];
  for (const edge of edges) {
    const sourceId = proxyFor.get(edge.source_id) ?? edge.source_id;
    const targetId = proxyFor.get(edge.target_id) ?? edge.target_id;
    if (sourceId === targetId) continue;
    logical.push({
      id: edge.id,
      sourceId,
      targetId,
      kind: edge.kind,
      virtual: false,
      viaNodeIds: [],
    });
  }
  return logical;
}

function bypassHidden(edges: readonly LogicalEdge[], hidden: ReadonlySet<string>): LogicalEdge[] {
  const outgoing = new Map<string, LogicalEdge[]>();
  for (const edge of edges) {
    const list = outgoing.get(edge.sourceId) ?? [];
    list.push(edge);
    outgoing.set(edge.sourceId, list);
  }

  const result: LogicalEdge[] = [];
  const seenIds = new Set<string>();
  const push = (edge: LogicalEdge) => {
    if (edge.sourceId === edge.targetId || seenIds.has(edge.id)) return;
    seenIds.add(edge.id);
    result.push(edge);
  };

  const walk = (origin: string, nodeId: string, via: string[], seen: Set<string>): void => {
    for (const edge of outgoing.get(nodeId) ?? []) {
      if (hidden.has(edge.targetId)) {
        if (seen.has(edge.targetId)) continue;
        const nextSeen = new Set(seen);
        nextSeen.add(edge.targetId);
        walk(origin, edge.targetId, [...via, edge.targetId], nextSeen);
        continue;
      }
      push({
        id: `virt:${origin}>${edge.targetId}:${via.join("+")}`,
        sourceId: origin,
        targetId: edge.targetId,
        kind: "virtual",
        virtual: true,
        viaNodeIds: via,
      });
    }
  };

  for (const edge of edges) {
    if (hidden.has(edge.sourceId)) continue;
    if (!hidden.has(edge.targetId)) {
      push(edge);
      continue;
    }
    walk(edge.sourceId, edge.targetId, [edge.targetId], new Set([edge.sourceId, edge.targetId]));
  }
  return result;
}

function placeWithDagre(graphNodes: GraphNode[], edges: LogicalEdge[]): LayoutNodeBox[] {
  if (graphNodes.length === 0) return [];
  const graph = new dagre.graphlib.Graph({ multigraph: true, compound: false });
  graph.setGraph({
    rankdir: "LR",
    nodesep: BRANCH_GAP,
    ranksep: RANK_GAP,
    edgesep: 8,
    marginx: CANVAS_MARGIN,
    marginy: CANVAS_MARGIN,
  });
  graph.setDefaultEdgeLabel(() => ({}));
  for (const node of graphNodes) {
    graph.setNode(node.id, { width: node.width, height: node.height });
  }
  edges.forEach((edge, index) => {
    graph.setEdge(edge.sourceId, edge.targetId, { minlen: 1, weight: 1 }, `${edge.id}:${index}`);
  });
  dagre.layout(graph);

  return graphNodes.map((node) => {
    const laid = graph.node(node.id) as { x?: number; y?: number } | undefined;
    const centerX = laid?.x ?? CANVAS_MARGIN + node.width / 2;
    const centerY = laid?.y ?? CANVAS_MARGIN + node.height / 2;
    return {
      id: node.id,
      x: centerX - node.width / 2,
      y: centerY - node.height / 2,
      width: node.width,
      height: node.height,
      row: 0,
      flow: "ltr" as const,
      visible: true,
      proxy: node.proxy,
      groupId: node.groupId,
    };
  });
}

function rankCenter(node: LayoutNodeBox): number {
  return Math.round(node.x + node.width / 2);
}

function applySnakeIfNeeded(
  nodes: LayoutNodeBox[],
  layoutMode: LayoutMode,
  viewportWidth: number | undefined,
): boolean {
  const visible = nodes.filter((node) => node.visible);
  const rankKeys = [...new Set(visible.map(rankCenter))].sort((a, b) => a - b);
  if (rankKeys.length < 2) return false;
  const maxRight = visible.reduce((max, node) => Math.max(max, node.x + node.width), 0);
  const overflows = viewportWidth != null && maxRight + CANVAS_MARGIN > viewportWidth;
  const shouldWrap = layoutMode === "compact" || rankKeys.length >= WRAP_RANK_THRESHOLD || overflows;
  if (!shouldWrap) return false;

  const mid = Math.ceil(rankKeys.length / 2);
  const row0Keys = new Set(rankKeys.slice(0, mid));
  const row1Keys = rankKeys.slice(mid);
  if (row1Keys.length === 0) return false;
  const row0 = visible.filter((node) => row0Keys.has(rankCenter(node)));
  const row1 = visible.filter((node) => !row0Keys.has(rankCenter(node)));
  const pitch =
    rankKeys.length >= 2 ? (rankKeys[rankKeys.length - 1]! - rankKeys[0]!) / (rankKeys.length - 1) : NODE_WIDTH + RANK_GAP;
  const rightmost = rankKeys[mid - 1] ?? rankKeys[0] ?? 0;
  const row0Bottom = row0.reduce((max, node) => Math.max(max, node.y + node.height), 0);
  const row1Top = row1.reduce((min, node) => Math.min(min, node.y), Number.POSITIVE_INFINITY);
  const shiftY = row0Bottom + SNAKE_ROW_GAP - row1Top;
  const row1Tagged = row1.map((node) => ({ node, key: rankCenter(node) }));

  for (const node of row0) {
    node.row = 0;
    node.flow = "ltr";
  }
  row1Keys.forEach((key, index) => {
    const center = rightmost - index * pitch;
    for (const item of row1Tagged) {
      if (item.key !== key) continue;
      item.node.x = center - item.node.width / 2;
      item.node.y += shiftY;
      item.node.row = 1;
      item.node.flow = "rtl";
    }
  });
  return true;
}

function enforceBranchLanes(nodes: LayoutNodeBox[], nodeById: ReadonlyMap<string, TopologyNode>): void {
  const grouped = new Map<string, LayoutNodeBox[]>();
  for (const node of nodes) {
    if (!node.visible || node.proxy || !node.groupId) continue;
    const list = grouped.get(node.groupId) ?? [];
    list.push(node);
    grouped.set(node.groupId, list);
  }
  for (const members of grouped.values()) {
    const ranks = new Map<number, LayoutNodeBox[]>();
    for (const node of members) {
      const key = rankCenter(node);
      const list = ranks.get(key) ?? [];
      list.push(node);
      ranks.set(key, list);
    }
    for (const rank of ranks.values()) {
      if (rank.length < 2) continue;
      const ordered = [...rank].sort((a, b) => {
        const ai = nodeById.get(a.id)?.branch_index ?? 0;
        const bi = nodeById.get(b.id)?.branch_index ?? 0;
        if (ai !== bi) return ai - bi;
        return a.id.localeCompare(b.id);
      });
      const heights = new Set(ordered.map((node) => node.height));
      if (heights.size === 1) {
        const tops = [...rank].map((node) => node.y).sort((a, b) => a - b);
        ordered.forEach((node, index) => {
          const top = tops[index];
          if (top != null) node.y = top;
        });
        continue;
      }
      const center = rank.reduce((sum, node) => sum + node.y + node.height / 2, 0) / rank.length;
      const total =
        ordered.reduce((sum, node) => sum + node.height, 0) + BRANCH_GAP * (ordered.length - 1);
      let top = center - total / 2;
      for (const node of ordered) {
        node.y = top;
        top += node.height + BRANCH_GAP;
      }
    }
  }
}

function routeEdges(edges: LogicalEdge[], boxes: ReadonlyMap<string, LayoutNodeBox>): LayoutEdgeGeometry[] {
  const visible = edges.filter((edge) => boxes.get(edge.sourceId)?.visible && boxes.get(edge.targetId)?.visible);
  const outgoing = new Map<string, LogicalEdge[]>();
  const incoming = new Map<string, LogicalEdge[]>();
  for (const edge of visible) {
    const source = boxes.get(edge.sourceId);
    const target = boxes.get(edge.targetId);
    if (!source || !target) continue;
    const outKey = `${edge.sourceId}:${exitSide(source)}`;
    const inKey = `${edge.targetId}:${entrySide(target)}`;
    const outList = outgoing.get(outKey) ?? [];
    outList.push(edge);
    outgoing.set(outKey, outList);
    const inList = incoming.get(inKey) ?? [];
    inList.push(edge);
    incoming.set(inKey, inList);
  }

  return visible.flatMap((edge) => {
    const source = boxes.get(edge.sourceId);
    const target = boxes.get(edge.targetId);
    if (!source || !target) return [];
    const outKey = `${edge.sourceId}:${exitSide(source)}`;
    const inKey = `${edge.targetId}:${entrySide(target)}`;
    const outList = outgoing.get(outKey) ?? [edge];
    const inList = incoming.get(inKey) ?? [edge];
    const center = dedupePoints(
      centerline(
        source,
        target,
        outList.indexOf(edge),
        outList.length,
        Math.max(0, inList.indexOf(edge)),
        inList.length,
      ),
    );
    return [
      {
        id: edge.id,
        sourceId: edge.sourceId,
        targetId: edge.targetId,
        kind: edge.kind,
        virtual: edge.virtual,
        viaNodeIds: edge.viaNodeIds,
        downstreamPath: makeTrack(center, TRACK_OFFSET, false),
        upstreamPath: makeTrack(center, -TRACK_OFFSET, true),
      },
    ];
  });
}

function exitSide(node: LayoutNodeBox): "left" | "right" {
  return node.flow === "ltr" ? "right" : "left";
}

function entrySide(node: LayoutNodeBox): "left" | "right" {
  return node.flow === "ltr" ? "left" : "right";
}

function port(
  node: LayoutNodeBox,
  side: "left" | "right",
  lane: number,
  laneCount: number,
): Point {
  const spread = Math.min(28, Math.max(0, laneCount - 1) * 8);
  const offset = laneCount <= 1 ? 0 : -spread / 2 + (lane * spread) / Math.max(1, laneCount - 1);
  const y = node.y + node.height / 2 + offset;
  return { x: side === "left" ? node.x : node.x + node.width, y };
}

function centerline(
  source: LayoutNodeBox,
  target: LayoutNodeBox,
  outLane: number,
  outCount: number,
  inLane: number,
  inCount: number,
): Point[] {
  const start = port(source, exitSide(source), Math.max(0, outLane), outCount);
  const end = port(target, entrySide(target), Math.max(0, inLane), inCount);
  if (source.row === target.row && Math.abs(start.y - end.y) < 0.5) return [start, end];
  if (target.row === source.row + 1) {
    const bulge = source.flow === "ltr" ? 36 : -36;
    const elbowX = start.x + bulge;
    return [start, { x: elbowX, y: start.y }, { x: elbowX, y: end.y }, end];
  }
  const midX = (start.x + end.x) / 2;
  return [start, { x: midX, y: start.y }, { x: midX, y: end.y }, end];
}

function makeTrack(center: Point[], distance: number, reverse: boolean): TrackGeometry {
  const offset = offsetPolyline(center, distance);
  const points = reverse ? [...offset].reverse() : offset;
  return {
    points,
    d: toSvgPath(points, CORNER_RADIUS),
    samples: sampleRounded(points, CORNER_RADIUS, 8),
    labelAnchor: pointAt(points, 0.5),
    arrow: arrowHead(points, 0.78),
  };
}

function hiddenBox(node: TopologyNode): LayoutNodeBox {
  return {
    id: node.id,
    x: 0,
    y: 0,
    width: NODE_WIDTH,
    height: NODE_HEIGHT,
    row: 0,
    flow: "ltr",
    visible: false,
    proxy: false,
    groupId: node.group_id,
  };
}

function measureGroups(
  groups: readonly TopologyGroup[],
  topologyNodes: readonly TopologyNode[],
  nodes: readonly LayoutNodeBox[],
  collapsed: ReadonlySet<string>,
): LayoutGroupBox[] {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  return groups.flatMap((group): LayoutGroupBox[] => {
    const branchCount = new Set(
      topologyNodes.filter((node) => node.group_id === group.id && node.branch_index != null).map((node) => node.branch_index),
    ).size;
    if (collapsed.has(group.id)) {
      const proxy = byId.get(proxyNodeId(group.id));
      if (!proxy?.visible) return [];
      return [
        {
          id: group.id,
          label: group.label,
          x: proxy.x - 8,
          y: proxy.y - GROUP_PAD_TOP,
          width: proxy.width + 16,
          height: proxy.height + GROUP_PAD_TOP + 8,
          collapsed: true,
          branchCount,
        },
      ];
    }
    const members = nodes.filter((node) => node.visible && nodeBelongsToGroup(node, group.id, groups));
    if (members.length === 0) return [];
    const minX = Math.min(...members.map((node) => node.x)) - GROUP_PAD_X;
    const minY = Math.min(...members.map((node) => node.y)) - GROUP_PAD_TOP;
    const maxX = Math.max(...members.map((node) => node.x + node.width)) + GROUP_PAD_X;
    const maxY = Math.max(...members.map((node) => node.y + node.height)) + GROUP_PAD_Y;
    return [
      {
        id: group.id,
        label: group.label,
        x: minX,
        y: minY,
        width: maxX - minX,
        height: maxY - minY,
        collapsed: false,
        branchCount,
      },
    ];
  });
}

function nodeBelongsToGroup(node: LayoutNodeBox, groupId: string, groups: readonly TopologyGroup[]): boolean {
  if (node.proxy) return node.groupId === groupId;
  if (!node.groupId) return false;
  if (node.groupId === groupId) return true;
  const byId = new Map(groups.map((group) => [group.id, group]));
  let current: string | null = node.groupId;
  const seen = new Set<string>();
  while (current && !seen.has(current)) {
    if (current === groupId) return true;
    seen.add(current);
    current = byId.get(current)?.parent_group_id ?? null;
  }
  return false;
}

function measureBounds(
  nodes: readonly LayoutNodeBox[],
  groups: readonly LayoutGroupBox[],
  edges: readonly LayoutEdgeGeometry[],
): { width: number; height: number } {
  let maxX = CANVAS_MARGIN;
  let maxY = CANVAS_MARGIN;
  for (const node of nodes) {
    if (!node.visible) continue;
    maxX = Math.max(maxX, node.x + node.width);
    maxY = Math.max(maxY, node.y + node.height);
  }
  for (const group of groups) {
    maxX = Math.max(maxX, group.x + group.width);
    maxY = Math.max(maxY, group.y + group.height);
  }
  for (const edge of edges) {
    for (const point of [...edge.downstreamPath.points, ...edge.upstreamPath.points]) {
      maxX = Math.max(maxX, point.x);
      maxY = Math.max(maxY, point.y);
    }
  }
  return { width: maxX + CANVAS_MARGIN, height: maxY + CANVAS_MARGIN };
}

export function emptyTopology(): Topology {
  return { groups: [], nodes: [], edges: [], external_services: [] };
}
