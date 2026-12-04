import { describe, expect, it } from "vitest";
import { layoutTopology } from "./layoutEngine";
import { createDemoScript } from "./mockReplay";

describe("离线 Demo", () => {
  it("线性脚本包含 8 个真实处理器、RMS 脉冲和同帧 UPSTREAM 打断", () => {
    const script = createDemoScript("linear");
    const again = createDemoScript("linear");
    expect(script.events[0]).toEqual(again.events[0]);
    const hello = script.events.find((event) => event.type === "session.hello");
    expect(hello?.type).toBe("session.hello");
    if (hello?.type !== "session.hello") return;
    expect(hello.payload.topology.nodes.filter((node) => !node.is_internal)).toHaveLength(8);
    expect(script.events.some((event) => event.type === "frame.batch" && event.payload.rms > 0)).toBe(true);
    expect(script.events.some((event) => event.type === "processor.state")).toBe(true);
    const interruptions = script.events.filter(
      (event) => event.type === "frame.event" && event.payload.frame_class === "InterruptionFrame",
    );
    expect(interruptions.length).toBeGreaterThanOrEqual(3);
    expect(new Set(interruptions.map((event) => (event.type === "frame.event" ? event.payload.frame_id : 0))).size).toBe(1);
    expect(interruptions.every((event) => event.type === "frame.event" && event.payload.direction === "upstream")).toBe(true);
  });

  it("并行脚本在折叠内部节点后仍布局出分支和分组框", () => {
    const script = createDemoScript("parallel");
    const hello = script.events.find((event) => event.type === "session.hello");
    if (hello?.type !== "session.hello") throw new Error("missing hello");
    expect(hello.payload.topology.groups[0]?.kind).toBe("parallel");
    const layout = layoutTopology({
      ...hello.payload.topology,
      showInternal: false,
      layoutMode: "dag",
      viewportWidth: 4000,
    });
    expect(layout.groups).toHaveLength(1);
    expect(layout.nodes.find((node) => node.id === "proc_source")?.visible).toBe(false);
    const llm = layout.nodes.find((node) => node.id === "proc_llm");
    const tool = layout.nodes.find((node) => node.id === "proc_tool");
    expect(llm?.visible).toBe(true);
    expect(tool?.visible).toBe(true);
    expect((llm?.y ?? 0) < (tool?.y ?? 0)).toBe(true);
    const frame = layout.groups[0];
    expect(frame && llm && tool).toBeTruthy();
    expect(llm && frame && llm.x).toBeGreaterThan(frame?.x ?? 0);
    expect(tool && frame && tool.y + tool.height).toBeLessThan((frame?.y ?? 0) + (frame?.height ?? 0));
  });
});
