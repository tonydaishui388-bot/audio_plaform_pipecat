import * as dagreNs from "dagre";
import type { LayoutMode, Topology, TopologyEdge, TopologyGroup, TopologyNode } from "../types/protocol";
import { CARD_WIDTH, GROUP_PAD, NODE_GAP_X, NODE_GAP_Y, measureNode } from "./geometry";
import { STAGE_SAFE_INSET, type Bounds } from "./viewMath";

export interface GroupProxy {
  groupId: string;
  label: string;
  count: number;
}

export interface PlacedNode {
  id: string;
  x: number;
  y: number;
  w: number;
  h: number;
  cardH: number;
  groupId: string | null;
  proxy: GroupProxy | null;
}

export interface PlacedGroup {
  id: string;
  label: string;
  x: number;
  y: number;
  w: number;
  h: number;
  collapsed: boolean;
}

export interface StageLayout {
  nodes: PlacedNode[];
  groups: PlacedGroup[];
  edges: TopologyEdge[];
  hiddenIds: string[];
  bounds: Bounds;
  wrapped: boolean;
}

interface WorkingNode {
  id: string;
  groupId: string | null;
  branchIndex: number | null;
  cardH: number;
  totalH: number;
  proxy: GroupProxy | null;
}

interface DagreApi {
  layout: (graph: dagreNs.graphlib.Graph) => void;
  graphlib: typeof dagreNs.graphlib;
}

function dagreApi(): DagreApi | null {
  const ns = dagreNs as DagreApi & { default?: DagreApi };
  if (typeof ns.layout === "function" && ns.graphlib) return ns;
  if (ns.default && typeof ns.default.layout === "function" && ns.default.graphlib) return ns.default;
  return null;
}

function edgePair(source: string, target: string): string {
  return `${source}\u0000${target}`;
}

/** 每个节点对只留一条边。已经有主管线时，丢掉反向的 dynamic 边，避免布局成环。 */
function forwardEdges(edges: TopologyEdge[]): TopologyEdge[] {
  const structural = edges.filter((edge) => edge.kind !== "dynamic");
  const linked = new Set<string>();
  for (const edge of structural) {
    linked.add(edgePair(edge.source_id, edge.target_id));
    linked.add(edgePair(edge.target_id, edge.source_id));
  }
  const extra: TopologyEdge[] = [];
  for (const edge of edges) {
    if (edge.kind !== "dynamic") continue;
    const forward = edgePair(edge.source_id, edge.target_id);
    const back = edgePair(edge.target_id, edge.source_id);
    if (linked.has(forward) || linked.has(back)) continue;
    linked.add(forward);
    linked.add(back);
    extra.push(edge);
  }
  return [...structural, ...extra];
}

function collapseInternal(
  nodes: TopologyNode[],
  edges: TopologyEdge[],
  showInternal: boolean,
): { nodes: TopologyNode[]; edges: TopologyEdge[]; hiddenIds: string[] } {
  if (showInternal) return { nodes, edges, hiddenIds: [] };
  const hiddenIds = nodes.filter((node) => node.is_internal).map((node) => node.id);
  if (hiddenIds.length === 0) return { nodes, edges, hiddenIds: [] };
  const hidden = new Set(hiddenIds);
  const visibleNodes = nodes.filter((node) => !node.is_internal);
  const visible = new Set(visibleNodes.map((node) => node.id));
  const outgoing = new Map<string, TopologyEdge[]>();
  for (const edge of edges) {
    const list = outgoing.get(edge.source_id) ?? [];
    list.push(edge);
    outgoing.set(edge.source_id, list);
  }
  const nextEdges: TopologyEdge[] = [];
  const seen = new Set<string>();
  for (const start of visible) {
    const queue = [...(outgoing.get(start) ?? [])];
    const walked = new Set<string>();
    while (queue.length > 0) {
      const edge = queue.shift();
      if (!edge) continue;
      if (hidden.has(edge.target_id)) {
        if (walked.has(edge.target_id)) continue;
        walked.add(edge.target_id);
        const more = outgoing.get(edge.target_id);
        if (more) queue.push(...more);
        continue;
      }
      if (!visible.has(edge.target_id)) continue;
      const key = edgePair(start, edge.target_id);
      if (seen.has(key)) continue;
      seen.add(key);
      nextEdges.push({
        id: `virt_${start}_${edge.target_id}`,
        source_id: start,
        target_id: edge.target_id,
        kind: edge.kind,
      });
    }
  }
  return { nodes: visibleNodes, edges: nextEdges, hiddenIds };
}

function collapseGroups(
  nodes: TopologyNode[],
  edges: TopologyEdge[],
  groups: TopologyGroup[],
  collapsed: ReadonlySet<string>,
  widgetCounts: Record<string, number>,
): { nodes: WorkingNode[]; edges: TopologyEdge[]; hiddenIds: string[] } {
  const labels = new Map(groups.map((group) => [group.id, group.label]));
  const members = new Map<string, TopologyNode[]>();
  const working: WorkingNode[] = [];
  const hiddenIds: string[] = [];
  for (const node of nodes) {
    if (node.group_id && collapsed.has(node.group_id)) {
      const list = members.get(node.group_id) ?? [];
      list.push(node);
      members.set(node.group_id, list);
      hiddenIds.push(node.id);
      continue;
    }
    const box = measureNode(widgetCounts[node.id] ?? 0, Boolean(node.external_service_id));
    working.push({
      id: node.id,
      groupId: node.group_id,
      branchIndex: node.branch_index,
      cardH: box.cardH,
      totalH: box.totalH,
      proxy: null,
    });
  }
  const remap = new Map<string, string>();
  for (const [groupId, groupMembers] of members) {
    const proxyId = `group:${groupId}`;
    for (const member of groupMembers) remap.set(member.id, proxyId);
    const box = measureNode(0, false);
    working.push({
      id: proxyId,
      groupId,
      branchIndex: 0,
      cardH: box.cardH,
      totalH: box.totalH,
      proxy: {
        groupId,
        label: labels.get(groupId) || groupId,
        count: groupMembers.length,
      },
    });
  }
  const nextEdges: TopologyEdge[] = [];
  const seen = new Set<string>();
  for (const edge of edges) {
    const source = remap.get(edge.source_id) ?? edge.source_id;
    const target = remap.get(edge.target_id) ?? edge.target_id;
    if (source === target) continue;
    const key = edgePair(source, target);
    if (seen.has(key)) continue;
    seen.add(key);
    nextEdges.push({ ...edge, source_id: source, target_id: target });
  }
  return { nodes: working, edges: nextEdges, hiddenIds };
}

function boundsOf(nodes: PlacedNode[], groups: PlacedGroup[]): Bounds {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  const include = (x: number, y: number, w: number, h: number) => {
    minX = Math.min(minX, x);
    minY = Math.min(minY, y);
    maxX = Math.max(maxX, x + w);
    maxY = Math.max(maxY, y + h);
  };
  for (const node of nodes) include(node.x, node.y, node.w, node.h);
  for (const group of groups) include(group.x, group.y, group.w, group.h);
  if (!Number.isFinite(minX)) return { x: 0, y: 0, w: 0, h: 0 };
  return { x: minX, y: minY, w: Math.max(0, maxX - minX), h: Math.max(0, maxY - minY) };
}

function groupsFor(nodes: PlacedNode[], topologyGroups: TopologyGroup[], collapsed: ReadonlySet<string>): PlacedGroup[] {
  const groups: PlacedGroup[] = [];
  for (const group of topologyGroups) {
    const members = nodes.filter((node) => node.groupId === group.id);
    if (members.length === 0) continue;
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const member of members) {
      minX = Math.min(minX, member.x);
      minY = Math.min(minY, member.y);
      maxX = Math.max(maxX, member.x + member.w);
      maxY = Math.max(maxY, member.y + member.cardH);
    }
    groups.push({
      id: group.id,
      label: group.label,
      x: minX - GROUP_PAD,
      y: minY - GROUP_PAD - 16,
      w: maxX - minX + GROUP_PAD * 2,
      h: maxY - minY + GROUP_PAD * 2 + 16,
      collapsed: collapsed.has(group.id),
    });
  }
  return groups;
}

function placeDagre(nodes: WorkingNode[], edges: TopologyEdge[]): PlacedNode[] | null {
  const api = dagreApi();
  if (!api || nodes.length === 0) return nodes.length === 0 ? [] : null;
  const graph = new api.graphlib.Graph();
  graph.setDefaultEdgeLabel(() => ({}));
  graph.setGraph({ rankdir: "LR", nodesep: NODE_GAP_Y, ranksep: NODE_GAP_X, marginx: 0, marginy: 0 });
  for (const node of nodes) {
    graph.setNode(node.id, { width: CARD_WIDTH, height: node.totalH });
  }
  const known = new Set(nodes.map((node) => node.id));
  for (const edge of edges) {
    if (!known.has(edge.source_id) || !known.has(edge.target_id)) continue;
    graph.setEdge(edge.source_id, edge.target_id);
  }
  try {
    api.layout(graph);
  } catch {
    return null;
  }
  const placed: PlacedNode[] = [];
  for (const node of nodes) {
    const laid = graph.node(node.id) as { x?: number; y?: number } | undefined;
    const x = laid?.x;
    const y = laid?.y;
    if (x == null || y == null || !Number.isFinite(x) || !Number.isFinite(y)) return null;
    placed.push({
      id: node.id,
      x: x - CARD_WIDTH / 2,
      y: y - node.totalH / 2,
      w: CARD_WIDTH,
      h: node.totalH,
      cardH: node.cardH,
      groupId: node.groupId,
      proxy: node.proxy,
    });
  }
  return placed;
}

function ranksOf(nodes: WorkingNode[], edges: TopologyEdge[]): Map<string, number> {
  const ids = nodes.map((node) => node.id);
  const indegree = new Map<string, number>(ids.map((id) => [id, 0]));
  const outgoing = new Map<string, string[]>(ids.map((id) => [id, []]));
  for (const edge of edges) {
    if (!indegree.has(edge.source_id) || !indegree.has(edge.target_id)) continue;
    outgoing.get(edge.source_id)?.push(edge.target_id);
    indegree.set(edge.target_id, (indegree.get(edge.target_id) ?? 0) + 1);
  }
  const rank = new Map<string, number>();
  const queue = ids.filter((id) => (indegree.get(id) ?? 0) === 0);
  for (const id of queue) rank.set(id, 0);
  const remaining = new Map(indegree);
  while (queue.length > 0) {
    const id = queue.shift();
    if (!id) continue;
    const current = rank.get(id) ?? 0;
    for (const next of outgoing.get(id) ?? []) {
      rank.set(next, Math.max(rank.get(next) ?? 0, current + 1));
      remaining.set(next, (remaining.get(next) ?? 1) - 1);
      if ((remaining.get(next) ?? 0) === 0) queue.push(next);
    }
  }
  for (const id of ids) {
    if (!rank.has(id)) rank.set(id, 0);
  }
  return rank;
}

function placeSnake(nodes: WorkingNode[], edges: TopologyEdge[], viewportWidth: number): PlacedNode[] {
  const rank = ranksOf(nodes, edges);
  const columns = new Map<number, WorkingNode[]>();
  for (const node of nodes) {
    const index = rank.get(node.id) ?? 0;
    const list = columns.get(index) ?? [];
    list.push(node);
    columns.set(index, list);
  }
  const ordered = [...columns.keys()].sort((a, b) => a - b);
  for (const key of ordered) {
    columns.get(key)?.sort((a, b) => (a.branchIndex ?? 0) - (b.branchIndex ?? 0) || a.id.localeCompare(b.id));
  }
  const chrome = STAGE_SAFE_INSET.left + STAGE_SAFE_INSET.right;
  const available = Math.max(CARD_WIDTH, (viewportWidth > 0 ? viewportWidth : 1280) - chrome);
  const colsPerRow = Math.max(1, Math.floor((available + NODE_GAP_X) / (CARD_WIDTH + NODE_GAP_X)));
  const columnList = ordered.map((key) => columns.get(key) ?? []);
  const stackHeight = (stack: WorkingNode[]) =>
    stack.reduce((sum, node, index) => sum + node.totalH + (index > 0 ? NODE_GAP_Y : 0), 0);
  const rowCount = Math.ceil(columnList.length / colsPerRow) || 1;
  const rowPitch: number[] = [];
  for (let row = 0; row < rowCount; row += 1) {
    let pitch = 118;
    for (let col = 0; col < colsPerRow; col += 1) {
      const stack = columnList[row * colsPerRow + col];
      if (!stack) continue;
      pitch = Math.max(pitch, stackHeight(stack));
    }
    rowPitch.push(pitch + 32);
  }
  const placed: PlacedNode[] = [];
  columnList.forEach((stack, columnIndex) => {
    const row = Math.floor(columnIndex / colsPerRow);
    const indexInRow = columnIndex % colsPerRow;
    const reversed = row % 2 === 1;
    const slot = reversed ? colsPerRow - 1 - indexInRow : indexInRow;
    const x = slot * (CARD_WIDTH + NODE_GAP_X);
    let y = 0;
    for (let prev = 0; prev < row; prev += 1) y += rowPitch[prev] ?? 0;
    for (const node of stack) {
      placed.push({
        id: node.id,
        x,
        y,
        w: CARD_WIDTH,
        h: node.totalH,
        cardH: node.cardH,
        groupId: node.groupId,
        proxy: node.proxy,
      });
      y += node.totalH + NODE_GAP_Y;
    }
  });
  return placed;
}

function readableScale(bounds: Bounds, viewportWidth: number): number {
  if (viewportWidth <= 0 || bounds.w <= 0) return 1;
  const chrome = STAGE_SAFE_INSET.left + STAGE_SAFE_INSET.right;
  return Math.max(CARD_WIDTH, viewportWidth - chrome) / bounds.w;
}

export function layoutStage(input: {
  topology: Topology;
  widgetCounts: Record<string, number>;
  showInternal: boolean;
  collapsedGroupIds: ReadonlySet<string>;
  mode: LayoutMode;
  viewportWidth: number;
}): StageLayout {
  const internal = collapseInternal(input.topology.nodes, input.topology.edges, input.showInternal);
  const grouped = collapseGroups(
    internal.nodes,
    internal.edges,
    input.topology.groups,
    input.collapsedGroupIds,
    input.widgetCounts,
  );
  const hiddenIds = [...internal.hiddenIds, ...grouped.hiddenIds];
  const edges = forwardEdges(grouped.edges);
  if (grouped.nodes.length === 0) {
    return {
      nodes: [],
      groups: [],
      edges: [],
      hiddenIds,
      bounds: { x: 0, y: 0, w: 0, h: 0 },
      wrapped: false,
    };
  }
  const linear = placeDagre(grouped.nodes, edges) ?? placeSnake(grouped.nodes, edges, input.viewportWidth);
  const linearGroups = groupsFor(linear, input.topology.groups, input.collapsedGroupIds);
  const linearBounds = boundsOf(linear, linearGroups);
  const forceWrap = input.mode === "compact";
  const tooTight = input.viewportWidth > 0 && readableScale(linearBounds, input.viewportWidth) < 0.55;
  const wrapped = forceWrap || tooTight;
  const nodes = wrapped ? placeSnake(grouped.nodes, edges, input.viewportWidth) : linear;
  const groups = wrapped ? groupsFor(nodes, input.topology.groups, input.collapsedGroupIds) : linearGroups;
  return {
    nodes,
    groups,
    edges,
    hiddenIds,
    bounds: boundsOf(nodes, groups),
    wrapped,
  };
}
