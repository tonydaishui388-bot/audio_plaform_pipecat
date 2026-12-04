/** 与视觉规范第 6.2 节对齐的几何常量。布局与卡片高度共用这一份，避免 DOM 与画布错位。 */
export const CARD_WIDTH = 216;
export const CARD_MIN_HEIGHT = 118;
export const NODE_GAP_X = 76;
export const NODE_GAP_Y = 44;
export const GROUP_PAD = 16;
export const VIEW_PAD = 48;
export const SATELLITE_BLOCK = 40;
export const TRACK_GAP = 10;

const CARD_CHROME = 102;

export function measureCard(widgetCount: number): number {
  const widgets = widgetCount > 0 ? widgetCount * 22 : 0;
  return Math.max(CARD_MIN_HEIGHT, CARD_CHROME + widgets + 2);
}

export function measureNode(widgetCount: number, hasService: boolean): { cardH: number; totalH: number } {
  const cardH = measureCard(widgetCount);
  return { cardH, totalH: cardH + (hasService ? SATELLITE_BLOCK : 0) };
}
