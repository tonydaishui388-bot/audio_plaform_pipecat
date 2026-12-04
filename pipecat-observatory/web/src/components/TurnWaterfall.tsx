import { turnAudioPath, type EventEnvelope, type TopologyNode, type TurnEventPayload, type TurnPhase } from "../types/protocol";
import { cx, formatMs } from "./format";
import { buildWaterfall, foldTurns, type WaterfallBar } from "./model";

const PHASE_LABEL: Record<TurnPhase, string> = {
  user_speaking: "用户说话",
  transcribing: "转写",
  thinking: "思考",
  synthesizing: "合成",
  assistant_speaking: "播报",
  completed: "完成",
  interrupted: "已打断",
};

export function TurnWaterfall({
  turns,
  events,
  nodes,
  sessionId,
  selectedTurnId,
  selectedFrameId,
  onSelectTurn,
  onSelectFrame,
}: {
  turns: TurnEventPayload[];
  events: EventEnvelope[];
  nodes: TopologyNode[];
  sessionId: string | null;
  selectedTurnId: number | null;
  selectedFrameId: number | null;
  onSelectTurn: (turnId: number) => void;
  onSelectFrame: (frameId: number) => void;
}) {
  const folded = foldTurns(turns);
  const model = buildWaterfall(events, folded, selectedTurnId, nodes);
  if (!model.turn) {
    return (
      <section className="panel waterfall">
        <header className="panel-head">
          <h2>Turn 瀑布</h2>
        </header>
        <div className="empty">
          <strong>这一轮还没记上</strong>
          <p>打字或说完一句之后，这里按时间展开转写、首字、首包和预缓冲。节点上的数字是上一轮留下的，不代表现在还在合成。</p>
        </div>
      </section>
    );
  }
  const note =
    model.bottleneck && model.bottleneckPct != null
      ? `主瓶颈 · ${model.bottleneck.label} ${model.bottleneckPct}%`
      : "这一轮还没有可比耗时";
  return (
    <section className="panel waterfall">
      <header className="panel-head">
        <h2>Turn {model.turn.turnId}</h2>
        <span className={cx("phase", model.turn.interrupted && "is-interrupted")}>{PHASE_LABEL[model.turn.phase]}</span>
        <span className="panel-note" title={note}>
          {note}
        </span>
      </header>
      <div className="wf-tabs obs-scroll" role="tablist" aria-label="对话轮次">
        {folded.map((turn) => (
          <button
            key={turn.turnId}
            type="button"
            role="tab"
            className={cx(turn.interrupted && "is-interrupted")}
            aria-selected={turn.turnId === model.turn?.turnId}
            onClick={() => onSelectTurn(turn.turnId)}
          >
            Turn {turn.turnId}
          </button>
        ))}
      </div>
      {sessionId ? (
        <div className="wf-audio">
          <label>
            <span>合成</span>
            <audio
              key={`tts-${model.turn.turnId}-${model.turn.phase}`}
              controls
              preload="none"
              src={turnAudioPath(sessionId, model.turn.turnId, "tts")}
            />
          </label>
          <label>
            <span>播放</span>
            <audio
              key={`played-${model.turn.turnId}-${model.turn.phase}`}
              controls
              preload="none"
              src={turnAudioPath(sessionId, model.turn.turnId, "played")}
            />
          </label>
        </div>
      ) : null}
      {model.bars.length === 0 ? (
        <div className="empty">
          <strong>里程碑尚未齐</strong>
          <p>收到 vad_stop、转写、首字或首包时间后，这里会标出最长的一段。</p>
        </div>
      ) : (
        <div className="wf-chart obs-scroll">
          <div className="wf-stack">
          {model.bars.map((bar) => (
            <WaterfallRow key={bar.id} bar={bar} axisMs={model.axisMs} bottleneck={model.bottleneck?.id === bar.id} selected={bar.frameId != null && bar.frameId === selectedFrameId} onSelectFrame={onSelectFrame} />
          ))}
          <div className="wf-row wf-axis" aria-hidden="true">
            <span />
            <span className="wf-axis-line">
              <i className="num">0</i>
              <i className="num">{formatMs(model.axisMs / 2)}</i>
              <i className="num">{formatMs(model.axisMs)}</i>
            </span>
            <span />
          </div>
          </div>
        </div>
      )}
    </section>
  );
}

function WaterfallRow({
  bar,
  axisMs,
  bottleneck,
  selected,
  onSelectFrame,
}: {
  bar: WaterfallBar;
  axisMs: number;
  bottleneck: boolean;
  selected: boolean;
  onSelectFrame: (frameId: number) => void;
}) {
  const left = Math.max(0, Math.min(100, (bar.startMs / axisMs) * 100));
  const width = Math.max(0, Math.min(100 - left, (bar.durationMs / axisMs) * 100));
  return (
    <button
      type="button"
      className={cx("wf-row", selected && "is-selected", bottleneck && "is-bottleneck")}
      title={bar.label}
      onClick={() => {
        if (bar.frameId != null) onSelectFrame(bar.frameId);
      }}
    >
      <span className="wf-label">{bar.label}</span>
      <span className="wf-track">
        <span className={cx("wf-bar", bar.className, bottleneck && "is-bottleneck")} style={{ left: `${left}%`, width: `${Math.max(width, 0.8)}%` }} />
      </span>
      <span className="num wf-dur">{formatMs(bar.durationMs)}</span>
    </button>
  );
}
