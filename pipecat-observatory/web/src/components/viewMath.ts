import { clamp } from "./format";

export interface ViewTransform {
  x: number;
  y: number;
  k: number;
}

export interface Bounds {
  x: number;
  y: number;
  w: number;
  h: number;
}

export function zoomAt(view: ViewTransform, sx: number, sy: number, deltaY: number): ViewTransform {
  const factor = deltaY < 0 ? 1.08 : 0.92;
  const k = clamp(view.k * factor, 0.35, 2.4);
  const wx = (sx - view.x) / view.k;
  const wy = (sy - view.y) / view.k;
  return { k, x: sx - wx * k, y: sy - wy * k };
}

export function zoomAroundCenter(view: ViewTransform, width: number, height: number, factor: number): ViewTransform {
  const k = clamp(view.k * factor, 0.35, 2.4);
  const sx = width / 2;
  const sy = height / 2;
  const wx = (sx - view.x) / view.k;
  const wy = (sy - view.y) / view.k;
  return { k, x: sx - wx * k, y: sy - wy * k };
}

export function panBy(view: ViewTransform, dx: number, dy: number): ViewTransform {
  return { ...view, x: view.x + dx, y: view.y + dy };
}

/** 左图例、右工具条占位之外，再留出规范要求的呼吸边。 */
export const STAGE_SAFE_INSET = { left: 200, right: 112, top: 48, bottom: 40 };

/** 再缩小就会让 13px 标题掉到难以扫读。放不下时改为平移，而不是继续缩小。 */
export const READABLE_SCALE = 0.88;

export function fitView(bounds: Bounds, width: number, height: number, _minScale = READABLE_SCALE): ViewTransform {
  if (bounds.w <= 0 || bounds.h <= 0 || width <= 0 || height <= 0) {
    return { x: STAGE_SAFE_INSET.left, y: STAGE_SAFE_INSET.top, k: 1 };
  }
  const inset = STAGE_SAFE_INSET;
  const availW = Math.max(160, width - inset.left - inset.right);
  const availH = Math.max(120, height - inset.top - inset.bottom);
  const fitted = Math.min(availW / bounds.w, availH / bounds.h, 1);
  const k = fitted >= READABLE_SCALE ? fitted : READABLE_SCALE;
  const contentW = bounds.w * k;
  const contentH = bounds.h * k;
  const x = inset.left + (contentW < availW ? (availW - contentW) / 2 : 0) - bounds.x * k;
  const y = inset.top + (contentH < availH ? (availH - contentH) / 2 : 0) - bounds.y * k;
  return { k, x, y };
}

export function screenToWorld(view: ViewTransform, sx: number, sy: number): { x: number; y: number } {
  return { x: (sx - view.x) / view.k, y: (sy - view.y) / view.k };
}
