/** 增量文本合并：兼容「全量快照」和「纯增量」两种上报。 */
export function mergeText(prev: string, delta: string): string {
  if (!delta) return prev;
  if (!prev) return delta;
  if (delta.startsWith(prev)) return delta;
  if (prev.endsWith(delta)) return prev;
  const max = Math.min(prev.length, delta.length);
  for (let size = max; size > 0; size -= 1) {
    if (prev.slice(-size) === delta.slice(0, size)) return prev + delta.slice(size);
  }
  return prev + delta;
}

export interface TextPart {
  think: boolean;
  text: string;
}

export function splitThink(text: string): TextPart[] {
  if (!text) return [];
  const parts: TextPart[] = [];
  const pattern = /<think>[\s\S]*?(?:<\/think>|$)/gi;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    const index = match.index ?? 0;
    if (index > last) parts.push({ think: false, text: text.slice(last, index) });
    parts.push({ think: true, text: match[0] });
    last = index + match[0].length;
  }
  if (last < text.length) parts.push({ think: false, text: text.slice(last) });
  if (parts.length === 0) parts.push({ think: false, text });
  return parts;
}
