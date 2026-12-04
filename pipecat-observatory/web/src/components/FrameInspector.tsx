import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { EventEnvelope, FrameHop, ObservatoryFilter, TaxonomyDocument, Topology, TurnEventPayload } from "../types/protocol";
import { isCategoryVisible, listCategories, toggleCategoryFilter } from "./categories";
import { cx, formatMs } from "./format";
import { buildCaptions, buildInspectorRows, displayName, foldTurns, rowVisible, type InspectorRow } from "./model";
import { splitThink } from "./textMerge";

const ROW_HEIGHT = 32;
const OVERSCAN = 6;

export function FrameInspector({
  events,
  turns,
  topology,
  filter,
  taxonomy,
  selectedFrameId,
  selectedTurnId,
  selectedNodeId,
  hops,
  onFilter,
  onSelectFrame,
  onClearNode,
}: {
  events: EventEnvelope[];
  turns: TurnEventPayload[];
  topology: Topology;
  filter: ObservatoryFilter;
  taxonomy: TaxonomyDocument | null;
  selectedFrameId: number | null;
  selectedTurnId: number | null;
  selectedNodeId: string | null;
  hops: FrameHop[];
  onFilter: (patch: Partial<ObservatoryFilter>) => void;
  onSelectFrame: (frameId: number | null) => void;
  onClearNode: () => void;
}) {
  const [tab, setTab] = useState<"frames" | "captions">("frames");
  const categories = listCategories(taxonomy);
  const rows = useMemo(() => buildInspectorRows(events), [events]);
  const visible = useMemo(
    () => rows.filter((row) => rowVisible(row, filter, taxonomy, selectedNodeId)),
    [rows, filter, taxonomy, selectedNodeId],
  );
  const selected =
    selectedFrameId == null
      ? null
      : (visible.find((row) => row.frameId === selectedFrameId) ??
        rows.find((row) => row.frameId === selectedFrameId) ??
        null);
  return (
    <section className="panel inspector">
      <header className="panel-head">
        <div className="tabs" role="tablist">
          <button type="button" role="tab" aria-selected={tab === "frames"} onClick={() => setTab("frames")}>
            帧流水
          </button>
          <button type="button" role="tab" aria-selected={tab === "captions"} onClick={() => setTab("captions")}>
            三栏字幕
          </button>
        </div>
        <span className="panel-note num">{visible.length}</span>
      </header>
      {tab === "frames" ? (
        <>
          <div className="filters">
            <input
              type="search"
              value={filter.query}
              placeholder="搜索类名、摘要、节点"
              aria-label="搜索帧"
              onChange={(event) => onFilter({ query: event.target.value })}
            />
            <div className="dir-switch" role="group" aria-label="方向">
              <button type="button" aria-pressed={filter.direction == null} onClick={() => onFilter({ direction: null })}>
                全部
              </button>
              <button type="button" aria-pressed={filter.direction === "downstream"} onClick={() => onFilter({ direction: "downstream" })}>
                →
              </button>
              <button type="button" aria-pressed={filter.direction === "upstream"} onClick={() => onFilter({ direction: "upstream" })}>
                ←
              </button>
            </div>
            {selectedNodeId ? (
              <button type="button" className="chip" onClick={onClearNode}>
                节点 {displayName(topology, selectedNodeId)} ×
              </button>
            ) : null}
          </div>
          <div className="chip-row obs-scroll">
            {categories.map((category) => {
              const on = isCategoryVisible(filter, taxonomy, category.category);
              return (
                <button
                  key={category.category}
                  type="button"
                  className={cx("chip", !on && "is-off")}
                  aria-pressed={on}
                  onClick={() => onFilter(toggleCategoryFilter(filter, taxonomy, category.category))}
                >
                  <i className={cx("swatch", category.swatchClass)} style={category.color ? { background: category.color } : undefined} />
                  {category.label}
                </button>
              );
            })}
          </div>
          {rows.length === 0 ? (
            <div className="empty">
              <strong>等待帧事件</strong>
              <p>转写、模型输出、打断和错误帧会按时间顺序出现在这里。</p>
            </div>
          ) : visible.length === 0 ? (
            <div className="empty">
              <strong>没有匹配的帧</strong>
              <p>放宽类别、方向或关键词后，帧会重新出现在这条虚拟列表里。</p>
            </div>
          ) : (
            <VirtualFrameList rows={visible} selectedFrameId={selectedFrameId} onSelectFrame={onSelectFrame} />
          )}
          <JsonPane row={selected} hops={hops} topology={topology} onClose={() => onSelectFrame(null)} />
        </>
      ) : (
        <CaptionView events={events} turns={turns} selectedTurnId={selectedTurnId} />
      )}
    </section>
  );
}

function VirtualFrameList({
  rows,
  selectedFrameId,
  onSelectFrame,
}: {
  rows: InspectorRow[];
  selectedFrameId: number | null;
  onSelectFrame: (frameId: number | null) => void;
}) {
  const scrollerRef = useRef<HTMLDivElement>(null);
  const pinRef = useRef(true);
  const [scrollTop, setScrollTop] = useState(0);
  const [height, setHeight] = useState(0);
  useEffect(() => {
    const el = scrollerRef.current;
    if (!el) return;
    const apply = () => setHeight(el.clientHeight);
    apply();
    const observer = new ResizeObserver(apply);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    const el = scrollerRef.current;
    if (!el || !pinRef.current) return;
    el.scrollTop = el.scrollHeight;
  }, [rows.length]);
  const start = Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - OVERSCAN);
  const end = Math.min(rows.length, Math.ceil((scrollTop + height) / ROW_HEIGHT) + OVERSCAN);
  const slice = rows.slice(start, end);
  return (
    <div
      className="frame-scroller obs-scroll"
      ref={scrollerRef}
      onScroll={(event) => {
        const el = event.currentTarget;
        pinRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
        setScrollTop(el.scrollTop);
      }}
    >
      <div style={{ height: rows.length * ROW_HEIGHT, position: "relative" }}>
        <div style={{ transform: `translateY(${start * ROW_HEIGHT}px)` }}>
          {slice.map((row) => (
            <button
              key={row.key}
              type="button"
              className={cx("frame-row", row.frameId != null && row.frameId === selectedFrameId && "is-selected")}
              style={{ height: ROW_HEIGHT }}
              onClick={() => {
                if (row.frameId != null) onSelectFrame(row.frameId);
              }}
            >
              <i className={cx("frame-bar", `swatch-${row.category}`)} />
              <span className="frame-dir">{row.direction === "downstream" ? "→" : "←"}</span>
              <span className={cx("frame-badge", row.firstPush && "is-new")}>{row.firstPush ? "NEW" : ""}</span>
              <span className="frame-main" title={`${row.title}\n${row.summary}`}>
                <span className="frame-class">{row.title}</span>
                <span className="frame-summary">{row.summary || "—"}</span>
              </span>
              <span className="num frame-wait">{row.waitMs == null ? "" : formatMs(row.waitMs)}</span>
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}

function JsonPane({
  row,
  hops,
  topology,
  onClose,
}: {
  row: InspectorRow | null;
  hops: FrameHop[];
  topology: Topology;
  onClose: () => void;
}) {
  if (!row) {
    return (
      <div className="json-panel json-empty">
        <p>点选一帧，查看脱敏载荷和单跳耗时。</p>
      </div>
    );
  }
  return (
    <div className="json-panel obs-scroll">
      <div className="json-head">
        <strong>{row.title}</strong>
        <span className="num">#{row.seq}</span>
        <button type="button" className="obs-btn tiny" onClick={onClose}>
          关闭
        </button>
      </div>
      {hops.length > 0 ? (
        <ol className="hop-list">
          {hops.map((hop, index) => (
            <li key={`${hop.seq}-${index}`}>
              <span>{hop.direction === "downstream" ? "→" : "←"}</span>
              <span>{displayName(topology, hop.source_id)}</span>
              <span className="num">{hop.queue_wait_ms == null ? "—" : formatMs(hop.queue_wait_ms)}</span>
            </li>
          ))}
        </ol>
      ) : null}
      <pre>{JSON.stringify(row.envelope, null, 2)}</pre>
    </div>
  );
}

function CaptionView({
  events,
  turns,
  selectedTurnId,
}: {
  events: EventEnvelope[];
  turns: TurnEventPayload[];
  selectedTurnId: number | null;
}) {
  const captions = useMemo(
    () => buildCaptions(events, foldTurns(turns), selectedTurnId),
    [events, turns, selectedTurnId],
  );
  return (
    <div className="caption-wrap">
      {captions.thinkAlert ? <div className="think-banner">检测到思考过程标记，请核对是否泄漏到播报</div> : null}
      {captions.interrupted ? <div className="think-banner is-soft">这一轮已被打断</div> : null}
      <div className="caption-grid">
        <Column title="STT 转写" kicker="用户">
          {captions.interim ? <p className="caption-interim">{captions.interim}</p> : null}
          <p className="caption-final">{captions.finalText || "尚无最终转写"}</p>
        </Column>
        <Column title="LLM 原文" kicker="模型" alert={captions.thinkAlert}>
          <RichText text={captions.llmText || "尚无模型输出"} />
          {captions.reasoningSnippet ? <p className="think-hit">{captions.reasoningSnippet}</p> : null}
        </Column>
        <Column title="TTS 播报" kicker="已放出">
          <RichText text={captions.ttsText || "尚无播报字幕"} />
        </Column>
      </div>
    </div>
  );
}

function Column({
  title,
  kicker,
  alert,
  children,
}: {
  title: string;
  kicker: string;
  alert?: boolean;
  children: ReactNode;
}) {
  return (
    <article className={cx("caption-col", alert && "is-alert")}>
      <header>
        <span>{kicker}</span>
        <h3>{title}</h3>
      </header>
      <div className="caption-body obs-scroll">{children}</div>
    </article>
  );
}

function RichText({ text }: { text: string }) {
  const parts = splitThink(text);
  return (
    <p>
      {parts.map((part, index) =>
        part.think ? (
          <mark key={index} className="think-hit">
            {part.text}
          </mark>
        ) : (
          <span key={index}>{part.text}</span>
        ),
      )}
    </p>
  );
}
