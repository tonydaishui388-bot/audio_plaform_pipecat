import { describe, expect, it } from "vitest";
import type { FrameCategory, FrameShape } from "../types/protocol";
import {
  FALLBACK_FRAME_STYLES,
  MAX_PARTICLES,
  admitParticle,
  createParticle,
  describeParticleVisual,
  paintParticleGlyph,
  pushVisual,
  ribbonThickness,
} from "./particleEngine";

const SHAPES: Record<FrameCategory, FrameShape> = {
  audio_in: "ribbon",
  vad_turn: "diamond",
  stt: "pill",
  llm: "comet",
  tts: "beam",
  control: "shockwave",
  metrics: "dot",
  custom: "hex",
};

function spawn(partial: Parameters<typeof createParticle>[0]) {
  return createParticle(partial, null, 0);
}

describe("粒子视觉形态", () => {
  it("八类帧使用规范里的几何形态", () => {
    (Object.keys(SHAPES) as FrameCategory[]).forEach((category) => {
      const visual = describeParticleVisual({
        frameId: 1,
        category,
        direction: "downstream",
        sourceId: "a",
        destId: "b",
        firstPush: true,
      });
      expect(visual.shape).toBe(SHAPES[category]);
      expect(visual.color).toBe(FALLBACK_FRAME_STYLES[category].color);
    });
  });

  it("音频光带粗细随 RMS 在 2px 到 8px 之间脉动", () => {
    expect(ribbonThickness(0)).toBe(2);
    expect(ribbonThickness(null)).toBe(2);
    expect(ribbonThickness(0.5)).toBe(5);
    expect(ribbonThickness(1)).toBe(8);
    expect(ribbonThickness(4)).toBe(8);
    const ribbon = describeParticleVisual({
      frameId: 1,
      category: "audio_in",
      direction: "downstream",
      sourceId: "a",
      destId: "b",
      firstPush: true,
      rms: 1,
    });
    expect(ribbon.lineWidth).toBe(8);
  });

  it("first_push 放大并发光，透传帧缩小并变淡", () => {
    expect(pushVisual(true)).toEqual({ scale: 1.3, alpha: 1, glow: true });
    expect(pushVisual(false)).toEqual({ scale: 0.85, alpha: 0.72, glow: false });
    const born = describeParticleVisual({
      frameId: 1,
      category: "stt",
      direction: "downstream",
      sourceId: "a",
      destId: "b",
      firstPush: true,
    });
    const passed = describeParticleVisual({
      frameId: 1,
      category: "stt",
      direction: "downstream",
      sourceId: "a",
      destId: "b",
      firstPush: false,
    });
    expect(born.diameter).toBeCloseTo(18 * 1.3);
    expect(passed.alpha).toBe(0.72);
    expect(passed.scale).toBe(0.85);
  });

  it("Interim 胶囊是空心，UPSTREAM 控制帧走冲击波", () => {
    const interim = describeParticleVisual({
      frameId: 1,
      category: "stt",
      direction: "downstream",
      sourceId: "a",
      destId: "b",
      firstPush: true,
      interim: true,
    });
    expect(interim.hollow).toBe(true);
    const shock = describeParticleVisual({
      frameId: 2,
      category: "control",
      direction: "upstream",
      sourceId: "b",
      destId: "a",
      firstPush: true,
      frameClass: "InterruptionFrame",
    });
    expect(shock.shockwave).toBe(true);
    expect(shock.shape).toBe("shockwave");
  });

  it("八种形态都会向 Canvas 发出绘制指令", () => {
    (Object.values(SHAPES) as FrameShape[]).forEach((shape) => {
      const calls: string[] = [];
      const ctx = new Proxy({} as CanvasRenderingContext2D, {
        get(_target, prop) {
          if (typeof prop !== "string") return undefined;
          return () => {
            calls.push(prop);
            return ctx;
          };
        },
        set() {
          return true;
        },
      });
      paintParticleGlyph(
        ctx,
        describeParticleVisual({
          frameId: 1,
          category: "custom",
          direction: "downstream",
          sourceId: "a",
          destId: "b",
          firstPush: true,
          shape,
        }),
        10,
        10,
        20,
      );
      expect(calls).toContain("beginPath");
    });
  });
});

describe("粒子上限", () => {
  function audio(frameId: number, rms = 0.2) {
    return spawn({
      frameId,
      category: "audio_in",
      direction: "downstream",
      sourceId: "a",
      destId: "b",
      firstPush: true,
      rms,
      frameClass: "InputAudioRawFrame",
    });
  }

  function control(frameId: number) {
    return spawn({
      frameId,
      category: "control",
      direction: "upstream",
      sourceId: "b",
      destId: "a",
      firstPush: true,
      frameClass: "InterruptionFrame",
    });
  }

  it("超过 400 时按 FIFO 合并同边音频，且绝不丢弃控制帧", () => {
    let particles = [] as ReturnType<typeof audio>[];
    for (let index = 0; index < MAX_PARTICLES; index += 1) particles = admitParticle(particles, audio(index));
    expect(particles).toHaveLength(MAX_PARTICLES);

    particles = admitParticle(particles, audio(MAX_PARTICLES, 0.9));
    expect(particles).toHaveLength(MAX_PARTICLES);
    expect(particles.some((particle) => particle.frameId === 0)).toBe(false);
    expect(particles[particles.length - 1]?.frameId).toBe(MAX_PARTICLES);
    expect(particles[particles.length - 1]?.rms).toBe(0.9);

    particles = admitParticle(particles, control(999));
    expect(particles).toHaveLength(MAX_PARTICLES);
    expect(particles.some((particle) => particle.frameId === 999)).toBe(true);

    let controls = [] as ReturnType<typeof control>[];
    for (let index = 0; index < MAX_PARTICLES; index += 1) controls = admitParticle(controls, control(index));
    controls = admitParticle(controls, control(1000));
    expect(controls).toHaveLength(MAX_PARTICLES + 1);
    expect(controls.some((particle) => particle.frameId === 1000)).toBe(true);

    const kept = admitParticle(controls, audio(90_007));
    expect(kept).toHaveLength(MAX_PARTICLES + 1);
    expect(kept.some((particle) => particle.frameId === 90_007)).toBe(false);
  });
});
