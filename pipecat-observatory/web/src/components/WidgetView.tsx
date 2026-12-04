import type { JsonValue, WidgetSlot, WidgetTone } from "../types/protocol";
import { isKnownWidget } from "../types/protocol";
import { cx, formatLoose, formatMetric } from "./format";

function toneClass(tone: WidgetTone | undefined): string {
  return `tone-${tone ?? "neutral"}`;
}

function formatUnit(value: string, unit: string | undefined): string {
  if (!unit) return value;
  return unit.length <= 2 ? `${value}${unit}` : `${value} ${unit}`;
}

export function WidgetView({ widget }: { widget: WidgetSlot }) {
  if (!isKnownWidget(widget)) {
    return (
      <div className="widget widget-fallback" title={widget.type}>
        <span className="widget-label">{widget.label}</span>
        <span className="widget-value num">{formatLoose(widget.value as JsonValue | undefined)}</span>
      </div>
    );
  }
  if (widget.type === "progress_bar") {
    const ratio = widget.max > 0 ? Math.max(0, Math.min(1, widget.value / widget.max)) : 0;
    return (
      <div className={cx("widget", toneClass(widget.tone))}>
        <span className="widget-label">{widget.label}</span>
        <span
          className="bar-track"
          role="progressbar"
          aria-valuenow={widget.value}
          aria-valuemin={0}
          aria-valuemax={widget.max}
          aria-label={widget.label}
        >
          <span style={{ width: `${ratio * 100}%` }} />
        </span>
        <span className="widget-value num">
          {formatUnit(`${formatMetric(widget.value)}/${formatMetric(widget.max)}`, widget.unit)}
        </span>
      </div>
    );
  }
  if (widget.type === "metric_pill") {
    return (
      <div className={cx("widget", toneClass(widget.tone))}>
        <span className="widget-label">{widget.label}</span>
        <span className="pill num">{formatUnit(formatMetric(widget.value), widget.unit)}</span>
      </div>
    );
  }
  if (widget.type === "badge") {
    return (
      <div className={cx("widget", toneClass(widget.tone))}>
        <span className="widget-label">{widget.label}</span>
        <span className="badge">{widget.value}</span>
      </div>
    );
  }
  return <Sparkline values={widget.value} label={widget.label} tone={widget.tone} unit={widget.unit} />;
}

function Sparkline({
  values,
  label,
  tone,
  unit,
}: {
  values: number[];
  label: string;
  tone: WidgetTone;
  unit?: string;
}) {
  const nums = values.filter((value) => Number.isFinite(value));
  const width = 120;
  const height = 16;
  const min = nums.length ? Math.min(...nums) : 0;
  const max = nums.length ? Math.max(...nums) : 1;
  const span = max - min || 1;
  const step = nums.length > 1 ? width / (nums.length - 1) : 0;
  const path = nums
    .map((value, index) => {
      const x = index * step;
      const y = height - ((value - min) / span) * (height - 2) - 1;
      return `${index === 0 ? "M" : "L"}${x.toFixed(1)} ${y.toFixed(1)}`;
    })
    .join(" ");
  const last = nums.length > 0 ? nums[nums.length - 1] : null;
  return (
    <div className={cx("widget", toneClass(tone))}>
      <span className="widget-label">{label}</span>
      <svg className="spark" viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
        {path ? <path d={path} /> : null}
      </svg>
      <span className="widget-value num">{last == null ? "—" : formatUnit(formatMetric(last), unit)}</span>
    </div>
  );
}
