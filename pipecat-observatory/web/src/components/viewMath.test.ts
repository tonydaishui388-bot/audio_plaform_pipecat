import { describe, expect, it } from "vitest";
import { READABLE_SCALE, STAGE_SAFE_INSET, fitView } from "./viewMath";

describe("fitView", () => {
  it("放不下时保持可读缩放，左上缘仍让开浮层", () => {
    const view = fitView({ x: 0, y: 0, w: 1800, h: 900 }, 1440, 520);
    expect(view.k).toBe(READABLE_SCALE);
    expect(view.x).toBeGreaterThanOrEqual(STAGE_SAFE_INSET.left - 0.5);
    expect(view.y).toBeGreaterThanOrEqual(STAGE_SAFE_INSET.top - 0.5);
  });

  it("小图在安全区内居中，四周至少留出呼吸边", () => {
    const view = fitView({ x: 10, y: 20, w: 400, h: 160 }, 1920, 700);
    expect(view.k).toBe(1);
    const left = view.x + 10;
    const top = view.y + 20;
    expect(left).toBeGreaterThanOrEqual(STAGE_SAFE_INSET.left);
    expect(top).toBeGreaterThanOrEqual(STAGE_SAFE_INSET.top);
    expect(left + 400).toBeLessThanOrEqual(1920 - STAGE_SAFE_INSET.right);
    expect(top + 160).toBeLessThanOrEqual(700 - STAGE_SAFE_INSET.bottom);
  });
});
