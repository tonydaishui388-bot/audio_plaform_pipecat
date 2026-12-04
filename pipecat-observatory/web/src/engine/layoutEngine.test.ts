import { describe, expect, it } from "vitest";
import type { TopologyEdge, TopologyGroup, TopologyNode } from "../types/protocol";
import { BRANCH_GAP, CANVAS_MARGIN, NODE_HEIGHT, NODE_WIDTH, RANK_GAP, layoutTopology } from "./layoutEngine";

function node(id: string, extra: Partial<TopologyNode> = {}): TopologyNode {
  return {
    id,
    name: `${id}#0`,
    display_name: id,
    class_name: "Processor",
    role: "custom",
    is_internal: false,
    group_id: null,
    branch_index: null,
    external_service_id: null,
    meta: {},
    ...extra,
  };
}

function edge(source: string, target: string): TopologyEdge {
  return { id: `e_${source}_${target}`, source_id: source, target_id: target, kind: "pipeline" };
}

function chain(ids: string[], extra: Partial<TopologyNode> = {}): { nodes: TopologyNode[]; edges: TopologyEdge[] } {
  return {
    nodes: ids.map((id) => node(id, extra)),
    edges: ids.slice(0, -1).map((id, index) => edge(id, ids[index + 1] ?? id)),
  };
}

function box(result: ReturnType<typeof layoutTopology>, id: string) {
  const found = result.nodes.find((item) => item.id === id);
  if (!found) throw new Error(`missing ${id}`);
  return found;
}

describe("layoutTopology 线性管线", () => {
  it("从左到右排布，水平间距 76，双轨上下相距 10px", () => {
    const graph = chain(["a", "b", "c", "d"]);
    const result = layoutTopology({
      ...graph,
      groups: [],
      showInternal: false,
      layoutMode: "dag",
      viewportWidth: 4000,
    });

    expect(result.wrapped).toBe(false);
    const nodes = ["a", "b", "c", "d"].map((id) => box(result, id));
    expect(nodes[0]?.x).toBeCloseTo(CANVAS_MARGIN, 0);
    expect(nodes[0]?.y).toBeCloseTo(CANVAS_MARGIN, 0);
    expect(nodes[0]?.width).toBe(NODE_WIDTH);
    expect(nodes[0]?.height).toBe(NODE_HEIGHT);
    for (let index = 1; index < nodes.length; index += 1) {
      const previous = nodes[index - 1];
      const current = nodes[index];
      expect(previous && current && current.x).toBeGreaterThan(previous?.x ?? 0);
      const gap = (current?.x ?? 0) - ((previous?.x ?? 0) + (previous?.width ?? 0));
      expect(gap).toBeGreaterThan(RANK_GAP - 2);
      expect(gap).toBeLessThan(RANK_GAP + 2);
      expect(Math.abs((current?.y ?? 0) - (previous?.y ?? 0))).toBeLessThan(0.5);
    }

    const link = result.edges.find((item) => item.sourceId === "a" && item.targetId === "b");
    expect(link).toBeTruthy();
    const down = link?.downstreamPath.points ?? [];
    const up = link?.upstreamPath.points ?? [];
    expect(down[0] && down[down.length - 1] && down[0].x).toBeLessThan(down[down.length - 1]?.x ?? 0);
    expect(up[0] && up[up.length - 1] && up[0].x).toBeGreaterThan(up[up.length - 1]?.x ?? 0);
    const downY = down[0]?.y ?? 0;
    const upY = up[0]?.y ?? 0;
    expect(upY - downY).toBeCloseTo(10, 1);
    expect(link?.downstreamPath.d.startsWith("M")).toBe(true);
    expect(link?.upstreamPath.d.startsWith("M")).toBe(true);
  });

  it("12 层线性长链自动折成蛇形两行", () => {
    const ids = Array.from({ length: 12 }, (_, index) => `n${index}`);
    const graph = chain(ids);
    const result = layoutTopology({
      ...graph,
      groups: [],
      showInternal: true,
      layoutMode: "dag",
      viewportWidth: 8000,
    });
    expect(result.wrapped).toBe(true);
    const first = box(result, "n0");
    const bend = box(result, "n5");
    const turned = box(result, "n6");
    const last = box(result, "n11");
    expect(first.row).toBe(0);
    expect(bend.row).toBe(0);
    expect(first.x).toBeLessThan(bend.x);
    expect(turned.row).toBe(1);
    expect(turned.flow).toBe("rtl");
    expect(last.flow).toBe("rtl");
    expect(turned.x).toBeGreaterThan(last.x);
    expect(bend.y).toBeLessThan(turned.y);
    expect(Math.abs(bend.x - turned.x)).toBeLessThan(2);
  });

  it("紧凑模式把短链也折成两行", () => {
    const graph = chain(["a", "b", "c", "d"]);
    const result = layoutTopology({
      ...graph,
      groups: [],
      showInternal: false,
      layoutMode: "compact",
      viewportWidth: 4000,
    });
    expect(result.wrapped).toBe(true);
    expect(box(result, "a").row).toBe(0);
    expect(box(result, "c").row).toBe(1);
    expect(box(result, "a").y).toBeLessThan(box(result, "c").y);
  });
});

describe("layoutTopology 并行分支", () => {
  const group: TopologyGroup = {
    id: "grp",
    label: "ParallelPipeline#0",
    kind: "parallel",
    parent_group_id: null,
  };

  it("按 branch_index 垂直展开，并画出包住分支的分组框", () => {
    const result = layoutTopology({
      groups: [group],
      showInternal: false,
      layoutMode: "dag",
      viewportWidth: 4000,
      nodes: [
        node("entry"),
        node("b0", { group_id: "grp", branch_index: 0, role: "llm" }),
        node("b1", { group_id: "grp", branch_index: 1, role: "tool" }),
        node("exit"),
      ],
      edges: [edge("entry", "b0"), edge("entry", "b1"), edge("b0", "exit"), edge("b1", "exit")],
    });
    const top = box(result, "b0");
    const bottom = box(result, "b1");
    const entry = box(result, "entry");
    const exit = box(result, "exit");
    expect(entry.x).toBeLessThan(top.x);
    expect(top.x).toBeLessThan(exit.x);
    expect(top.y + top.height).toBeLessThanOrEqual(bottom.y);
    expect(bottom.y - (top.y + top.height)).toBeGreaterThanOrEqual(BRANCH_GAP - 1);
    const frame = result.groups.find((item) => item.id === "grp");
    expect(frame).toBeTruthy();
    for (const branch of [top, bottom]) {
      expect(branch.x).toBeGreaterThan(frame?.x ?? 0);
      expect(branch.y).toBeGreaterThan(frame?.y ?? 0);
      expect(branch.x + branch.width).toBeLessThan((frame?.x ?? 0) + (frame?.width ?? 0));
      expect(branch.y + branch.height).toBeLessThan((frame?.y ?? 0) + (frame?.height ?? 0));
    }
    expect(result.edges).toHaveLength(4);
    expect(result.edges.every((item) => item.downstreamPath.points.length >= 2)).toBe(true);
  });

  it("折叠分组后，分支收成一个代理节点", () => {
    const result = layoutTopology({
      groups: [group],
      showInternal: false,
      layoutMode: "dag",
      collapsedGroupIds: ["grp"],
      nodes: [
        node("entry"),
        node("b0", { group_id: "grp", branch_index: 0 }),
        node("b1", { group_id: "grp", branch_index: 1 }),
        node("exit"),
      ],
      edges: [edge("entry", "b0"), edge("entry", "b1"), edge("b0", "exit"), edge("b1", "exit")],
    });
    expect(box(result, "b0").visible).toBe(false);
    expect(box(result, "b1").visible).toBe(false);
    const proxy = result.nodes.find((item) => item.proxy && item.visible);
    expect(proxy?.id).toBe("group:grp");
    expect(result.edges.some((item) => item.targetId === "group:grp")).toBe(true);
    expect(result.edges.some((item) => item.sourceId === "group:grp")).toBe(true);
    expect(result.groups.find((item) => item.id === "grp")?.collapsed).toBe(true);
  });
});

describe("layoutTopology 内部节点折叠", () => {
  it("默认穿透内部节点，把上下游收成一条虚拟边", () => {
    const result = layoutTopology({
      groups: [],
      showInternal: false,
      layoutMode: "dag",
      viewportWidth: 4000,
      nodes: [node("a"), node("i1", { is_internal: true, role: "internal" }), node("i2", { is_internal: true, role: "internal" }), node("b")],
      edges: [edge("a", "i1"), edge("i1", "i2"), edge("i2", "b")],
    });
    expect(box(result, "i1").visible).toBe(false);
    expect(box(result, "i2").visible).toBe(false);
    expect(result.edges).toHaveLength(1);
    const virtual = result.edges[0];
    expect(virtual?.sourceId).toBe("a");
    expect(virtual?.targetId).toBe("b");
    expect(virtual?.virtual).toBe(true);
    expect(virtual?.viaNodeIds).toEqual(["i1", "i2"]);
    expect(box(result, "a").x).toBeLessThan(box(result, "b").x);
    for (const item of result.edges) {
      expect(box(result, item.sourceId).visible).toBe(true);
      expect(box(result, item.targetId).visible).toBe(true);
    }
  });

  it("显示内部节点时保留原始两段边，并按从左到右插入", () => {
    const result = layoutTopology({
      groups: [],
      showInternal: true,
      layoutMode: "dag",
      viewportWidth: 4000,
      nodes: [node("a"), node("i", { is_internal: true, role: "internal" }), node("b")],
      edges: [edge("a", "i"), edge("i", "b")],
    });
    expect(result.nodes.filter((item) => item.visible)).toHaveLength(3);
    expect(box(result, "a").x).toBeLessThan(box(result, "i").x);
    expect(box(result, "i").x).toBeLessThan(box(result, "b").x);
    expect(result.edges.map((item) => `${item.sourceId}->${item.targetId}`).sort()).toEqual(["a->i", "i->b"]);
  });

  it("ParallelPipeline 的 Source/Sink 被穿透后仍保留分叉和汇聚", () => {
    const result = layoutTopology({
      groups: [
        { id: "grp", label: "ParallelPipeline#0", kind: "parallel", parent_group_id: null },
      ],
      showInternal: false,
      layoutMode: "dag",
      viewportWidth: 4000,
      nodes: [
        node("entry"),
        node("src", { is_internal: true, role: "internal", group_id: "grp" }),
        node("b0", { group_id: "grp", branch_index: 0 }),
        node("b1", { group_id: "grp", branch_index: 1 }),
        node("sink", { is_internal: true, role: "internal", group_id: "grp" }),
        node("exit"),
      ],
      edges: [
        edge("entry", "src"),
        edge("src", "b0"),
        edge("src", "b1"),
        edge("b0", "sink"),
        edge("b1", "sink"),
        edge("sink", "exit"),
      ],
    });
    expect(box(result, "src").visible).toBe(false);
    expect(box(result, "sink").visible).toBe(false);
    expect(box(result, "b0").y).toBeLessThan(box(result, "b1").y);
    const fanOut = result.edges.filter((item) => item.sourceId === "entry");
    expect(fanOut.map((item) => item.targetId).sort()).toEqual(["b0", "b1"]);
    expect(fanOut.every((item) => item.viaNodeIds.includes("src"))).toBe(true);
    const fanIn = result.edges.filter((item) => item.targetId === "exit");
    expect(fanIn.map((item) => item.sourceId).sort()).toEqual(["b0", "b1"]);
    expect(fanIn.every((item) => item.viaNodeIds.includes("sink"))).toBe(true);
  });
});
