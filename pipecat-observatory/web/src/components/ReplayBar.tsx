import { Pause, Play } from "lucide-react";
import type { ReplaySpeed } from "../types/protocol";
import { cx, formatClock } from "./format";

const SPEEDS: ReplaySpeed[] = [0.25, 0.5, 1, 2];

export function ReplayBar({
  active,
  playing,
  speed,
  cursorMs,
  durationMs,
  onTogglePlay,
  onSpeed,
  onScrub,
  onLive,
}: {
  active: boolean;
  playing: boolean;
  speed: ReplaySpeed;
  cursorMs: number;
  durationMs: number;
  onTogglePlay: () => void;
  onSpeed: (speed: ReplaySpeed) => void;
  onScrub: (cursorMs: number) => void;
  onLive: () => void;
}) {
  const duration = Math.max(0, durationMs);
  const cursor = Math.min(Math.max(0, cursorMs), duration || cursorMs);
  const pct = duration > 0 ? (Math.min(cursor, duration) / duration) * 100 : 0;
  return (
    <footer className={cx("replay", active && "is-active")}>
      <button type="button" className="obs-btn icon" aria-label={playing ? "暂停回放" : "播放回放"} onClick={onTogglePlay}>
        {playing ? <Pause size={14} /> : <Play size={14} />}
      </button>
      <div className="replay-speeds" role="group" aria-label="回放倍速">
        {SPEEDS.map((item) => (
          <button key={item} type="button" className="obs-btn tiny" aria-pressed={speed === item} onClick={() => onSpeed(item)}>
            {item}x
          </button>
        ))}
      </div>
      <input
        className="replay-range"
        type="range"
        min={0}
        max={duration || 0}
        step={0.1}
        value={duration > 0 ? Math.min(cursor, duration) : 0}
        disabled={duration <= 0}
        aria-label="回放进度"
        style={{ background: `linear-gradient(to right, var(--border-active) ${pct}%, var(--surface-3) ${pct}%)` }}
        onChange={(event) => onScrub(Number(event.target.value))}
      />
      <span className="num replay-time">
        {formatClock(cursor)} / {formatClock(duration)}
      </span>
      <button type="button" className="obs-btn" onClick={onLive}>
        回到 Live
      </button>
    </footer>
  );
}
