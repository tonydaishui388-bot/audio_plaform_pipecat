import {
  AudioLines,
  Box,
  Filter,
  GitBranch,
  Hexagon,
  Layers,
  Megaphone,
  Mic,
  Sparkles,
  Timer,
  Volume2,
  Waves,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import type { NodeRuntimeStats, ProcessorRole, ProcessorStatus, TopologyNode } from "../types/protocol";
import { cx, formatMs, formatRate } from "./format";
import { WidgetView } from "./WidgetView";

const ROLE_ICON: Record<ProcessorRole, LucideIcon> = {
  transport_in: Mic,
  transport_out: Volume2,
  stt: AudioLines,
  vad: Waves,
  aggregator: Layers,
  llm: Sparkles,
  tts: Megaphone,
  sync: Timer,
  router: GitBranch,
  filter: Filter,
  tool: Wrench,
  internal: Box,
  custom: Hexagon,
};

const STATUS_LABEL: Record<ProcessorStatus, string> = {
  idle: "IDLE",
  active: "LIVE",
  buffering: "BUFFER",
  warn: "WARN",
  error: "ERROR",
};

const LATENCY_DANGER_MS = 500;

function latencyClass(ms: number | null): string {
  if (ms == null) return "is-muted";
  if (ms > LATENCY_DANGER_MS) return "is-danger-text";
  return "";
}

export function ProcessorCard({
  node,
  stats,
  selected,
  dimmed,
  danger,
  onSelect,
  onInspectError,
}: {
  node: TopologyNode;
  stats: NodeRuntimeStats | undefined;
  selected: boolean;
  dimmed: boolean;
  danger: boolean;
  onSelect: () => void;
  onInspectError: () => void;
}) {
  const status = stats?.status ?? "idle";
  const Icon = ROLE_ICON[node.role] ?? Hexagon;
  const ttfb = stats?.ttfb_ms ?? null;
  const widgets = stats?.widgets ?? [];
  const level = Math.max(0, Math.min(1, Math.max(stats?.in_fps ?? 0, stats?.out_fps ?? 0) / 48));
  const title = [
    node.display_name || node.name,
    node.name,
    ttfb == null ? "还没有本节点自己测到的首包时间" : `本节点首包 ${formatMs(ttfb)}`,
    stats?.detail,
  ]
    .filter(Boolean)
    .join("\n");
  return (
    <div
      className={cx("proc-card", selected && "is-selected", dimmed && "is-dimmed", danger && "is-danger")}
      role="button"
      tabIndex={0}
      title={title}
      onClick={onSelect}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onSelect();
        }
      }}
    >
      <div className="proc-head">
        <Icon size={14} strokeWidth={1.75} aria-hidden="true" />
        <span className="proc-title">{node.display_name || node.name}</span>
        <span className={cx("lamp", `lamp-${status}`)} title={STATUS_LABEL[status]} />
      </div>
      <div className="proc-instance">{node.name}</div>
      <div className="proc-metrics">
        <span>
          IN <b className="num">{formatRate(stats?.in_fps ?? 0)}</b>/s
        </span>
        <span>
          OUT <b className="num">{formatRate(stats?.out_fps ?? 0)}</b>/s
        </span>
        <span className={cx("metric-ttfb", latencyClass(ttfb))}>
          TTFB <b className="num">{formatMs(ttfb)}</b>
        </span>
      </div>
      <span className="activity" aria-hidden="true">
        {Array.from({ length: 7 }, (_, index) => {
          const scale = Math.max(0.18, Math.min(1, level * 7 - index));
          return <i key={index} className={scale > 0.22 ? "is-lit" : undefined} style={{ transform: `scaleY(${scale})` }} />;
        })}
      </span>
      {widgets.length > 0 ? (
        <div className="proc-widgets">
          {widgets.map((widget, index) => (
            <WidgetView key={`${widget.key}-${index}`} widget={widget} />
          ))}
        </div>
      ) : null}
      {danger ? (
        <button
          type="button"
          className="err-badge"
          aria-label="查看错误帧"
          onClick={(event) => {
            event.stopPropagation();
            onInspectError();
          }}
        >
          !
        </button>
      ) : null}
    </div>
  );
}
