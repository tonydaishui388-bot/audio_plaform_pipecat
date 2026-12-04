/** 布局与粒子共用的平面几何。坐标单位是 CSS 像素，y 向下。 */

export interface Point {
  x: number;
  y: number;
}

export interface ArrowHead {
  tip: Point;
  left: Point;
  right: Point;
}

export function distance(a: Point, b: Point): number {
  return Math.hypot(b.x - a.x, b.y - a.y);
}

export function dedupePoints(points: readonly Point[], epsilon = 0.5): Point[] {
  const out: Point[] = [];
  for (const point of points) {
    const prev = out[out.length - 1];
    if (!prev || distance(prev, point) > epsilon) out.push(point);
  }
  return out;
}

/** 沿行进方向顺时针旋转 90°。向右走时法线朝上（屏幕 y 减小）。 */
export function segmentNormal(a: Point, b: Point): Point {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const len = Math.hypot(dx, dy) || 1;
  return { x: dy / len, y: -dx / len };
}

/**
 * 把折线沿法线平移。distance > 0 时，水平向右的线段会向上偏移。
 * 拐角使用斜接，并限制斜接长度，避免尖刺。
 */
export function offsetPolyline(points: readonly Point[], distance: number): Point[] {
  if (points.length === 0) return [];
  const first = points[0];
  if (!first) return [];
  if (points.length === 1) return [{ x: first.x, y: first.y - distance }];

  const normals: Point[] = [];
  for (let index = 0; index < points.length - 1; index += 1) {
    const start = points[index];
    const end = points[index + 1];
    if (start && end) normals.push(segmentNormal(start, end));
  }

  return points.map((point, index) => {
    const incoming = normals[Math.max(0, index - 1)];
    const outgoing = normals[Math.min(normals.length - 1, index)];
    if (!incoming || !outgoing) return { x: point.x, y: point.y };
    let nx = incoming.x + outgoing.x;
    let ny = incoming.y + outgoing.y;
    const len = Math.hypot(nx, ny);
    if (len < 1e-6) return { x: point.x, y: point.y };
    nx /= len;
    ny /= len;
    const cos = incoming.x * nx + incoming.y * ny;
    const miter = Math.min(1.8, 1 / Math.max(0.35, cos));
    return {
      x: point.x + nx * distance * miter,
      y: point.y + ny * distance * miter,
    };
  });
}

export function polylineLength(points: readonly Point[]): number {
  let total = 0;
  for (let index = 0; index < points.length - 1; index += 1) {
    const start = points[index];
    const end = points[index + 1];
    if (start && end) total += distance(start, end);
  }
  return total;
}

/** t 为 0..1 的弧长参数。 */
export function pointAt(points: readonly Point[], t: number): Point {
  const first = points[0];
  if (!first) return { x: 0, y: 0 };
  const last = points[points.length - 1] ?? first;
  if (points.length === 1 || t <= 0) return first;
  if (t >= 1) return last;
  const total = polylineLength(points);
  if (total <= 0) return first;
  let remain = t * total;
  for (let index = 0; index < points.length - 1; index += 1) {
    const start = points[index];
    const end = points[index + 1];
    if (!start || !end) continue;
    const len = distance(start, end);
    if (remain <= len || index === points.length - 2) {
      const u = len === 0 ? 0 : Math.min(1, remain / len);
      return { x: start.x + (end.x - start.x) * u, y: start.y + (end.y - start.y) * u };
    }
    remain -= len;
  }
  return last;
}

/** 取弧长参数 [t0, t1] 上的子折线。t1 < t0 时结果反向。 */
export function slicePolyline(points: readonly Point[], t0: number, t1: number): Point[] {
  if (points.length === 0) return [];
  const reverse = t1 < t0;
  const start = clamp01(Math.min(t0, t1));
  const end = clamp01(Math.max(t0, t1));
  const total = polylineLength(points);
  if (total <= 0) return [pointAt(points, start)];
  const out: Point[] = [pointAt(points, start)];
  let walked = 0;
  for (let index = 0; index < points.length - 1; index += 1) {
    const next = points[index + 1];
    const current = points[index];
    if (!current || !next) continue;
    const len = distance(current, next);
    const vertexT = (walked + len) / total;
    if (vertexT > start && vertexT < end) out.push(next);
    walked += len;
  }
  out.push(pointAt(points, end));
  const cleaned = dedupePoints(out);
  return reverse ? cleaned.reverse() : cleaned;
}

function clamp01(value: number): number {
  if (value < 0) return 0;
  if (value > 1) return 1;
  return value;
}

function formatCoord(value: number): string {
  const rounded = Math.round(value * 100) / 100;
  return String(rounded);
}

function formatPoint(point: Point): string {
  return `${formatCoord(point.x)} ${formatCoord(point.y)}`;
}

/** 圆角折线，拐角半径会被限制在相邻边长的一半以内。 */
export function toSvgPath(points: readonly Point[], radius: number): string {
  const first = points[0];
  if (!first) return "";
  if (points.length === 1) return `M ${formatPoint(first)}`;
  let path = `M ${formatPoint(first)}`;
  if (points.length === 2) {
    const end = points[1];
    return end ? `${path} L ${formatPoint(end)}` : path;
  }
  for (let index = 1; index < points.length - 1; index += 1) {
    const prev = points[index - 1];
    const current = points[index];
    const next = points[index + 1];
    if (!prev || !current || !next) continue;
    const lenIn = distance(prev, current);
    const lenOut = distance(current, next);
    const used = Math.min(radius, lenIn / 2, lenOut / 2);
    if (lenIn < 1e-6 || lenOut < 1e-6 || used < 0.5) {
      path += ` L ${formatPoint(current)}`;
      continue;
    }
    const inX = (current.x - prev.x) / lenIn;
    const inY = (current.y - prev.y) / lenIn;
    const outX = (next.x - current.x) / lenOut;
    const outY = (next.y - current.y) / lenOut;
    const enter = { x: current.x - inX * used, y: current.y - inY * used };
    const leave = { x: current.x + outX * used, y: current.y + outY * used };
    path += ` L ${formatPoint(enter)} Q ${formatPoint(current)} ${formatPoint(leave)}`;
  }
  const last = points[points.length - 1];
  if (last) path += ` L ${formatPoint(last)}`;
  return path;
}

function lerp(a: Point, b: Point, t: number): Point {
  return { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t };
}

function quadratic(start: Point, control: Point, end: Point, t: number): Point {
  const u = 1 - t;
  return {
    x: u * u * start.x + 2 * u * t * control.x + t * t * end.x,
    y: u * u * start.y + 2 * u * t * control.y + t * t * end.y,
  };
}

/** 圆角后的采样点，供粒子沿真实轨迹移动。 */
export function sampleRounded(points: readonly Point[], radius: number, step = 8): Point[] {
  const first = points[0];
  if (!first) return [];
  if (points.length < 3) return dedupePoints(points);
  const out: Point[] = [];
  const pushLine = (from: Point, to: Point) => {
    const len = distance(from, to);
    const steps = Math.max(1, Math.ceil(len / step));
    for (let index = 1; index <= steps; index += 1) out.push(lerp(from, to, index / steps));
  };

  let cursor = first;
  out.push(first);
  for (let index = 1; index < points.length - 1; index += 1) {
    const prev = points[index - 1];
    const current = points[index];
    const next = points[index + 1];
    if (!prev || !current || !next) continue;
    const lenIn = distance(prev, current);
    const lenOut = distance(current, next);
    const used = Math.min(radius, lenIn / 2, lenOut / 2);
    if (lenIn < 1e-6 || lenOut < 1e-6 || used < 0.5) {
      pushLine(cursor, current);
      cursor = current;
      continue;
    }
    const inX = (current.x - prev.x) / lenIn;
    const inY = (current.y - prev.y) / lenIn;
    const outX = (next.x - current.x) / lenOut;
    const outY = (next.y - current.y) / lenOut;
    const enter = { x: current.x - inX * used, y: current.y - inY * used };
    const leave = { x: current.x + outX * used, y: current.y + outY * used };
    pushLine(cursor, enter);
    const curveSteps = 6;
    for (let stepIndex = 1; stepIndex <= curveSteps; stepIndex += 1) {
      out.push(quadratic(enter, current, leave, stepIndex / curveSteps));
    }
    cursor = leave;
  }
  const last = points[points.length - 1];
  if (last) pushLine(cursor, last);
  return dedupePoints(out, 0.4);
}

export function arrowHead(points: readonly Point[], at = 0.78, length = 7): ArrowHead | null {
  if (points.length < 2) return null;
  const tip = pointAt(points, at);
  const back = pointAt(points, Math.max(0, at - 0.08));
  const angle = Math.atan2(tip.y - back.y, tip.x - back.x);
  const wing = 2.6;
  return {
    tip,
    left: {
      x: tip.x - length * Math.cos(angle) + wing * Math.cos(angle + Math.PI / 2),
      y: tip.y - length * Math.sin(angle) + wing * Math.sin(angle + Math.PI / 2),
    },
    right: {
      x: tip.x - length * Math.cos(angle) + wing * Math.cos(angle - Math.PI / 2),
      y: tip.y - length * Math.sin(angle) + wing * Math.sin(angle - Math.PI / 2),
    },
  };
}
