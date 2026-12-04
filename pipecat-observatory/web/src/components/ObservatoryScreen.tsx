import { useState } from "react";
import type { ObservatoryStoreActions, ObservatoryStoreState } from "../types/protocol";
import { FrameInspector } from "./FrameInspector";
import { HudHeader, type SessionChoice } from "./HudHeader";
import { PipelineStage } from "./PipelineStage";
import { ReplayBar } from "./ReplayBar";
import { TurnWaterfall } from "./TurnWaterfall";
import "../styles/observatory.css";

export interface ObservatoryScreenProps {
  state: ObservatoryStoreState;
  actions: ObservatoryStoreActions;
  sessions?: SessionChoice[];
}

export function ObservatoryScreen({ state, actions, sessions }: ObservatoryScreenProps) {
  const [stageRatio, setStageRatio] = useState(0.54);
  const [columnRatio, setColumnRatio] = useState(0.52);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const stageFocused = stageRatio >= 0.75;
  const frozen = state.connection === "paused" || (state.connection === "replay" && !state.replay.playing);

  const dragRow = (event: React.PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    const screen = event.currentTarget.parentElement;
    if (!screen) return;
    const rect = screen.getBoundingClientRect();
    const move = (ev: PointerEvent) => {
      const available = rect.height - 56 - 38;
      if (available <= 0) return;
      const next = (ev.clientY - rect.top - 56) / available;
      setStageRatio(Math.min(0.8, Math.max(0.32, next)));
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  const dragColumn = (event: React.PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    const row = event.currentTarget.parentElement;
    if (!row) return;
    const rect = row.getBoundingClientRect();
    const move = (ev: PointerEvent) => {
      if (rect.width <= 0) return;
      const next = (ev.clientX - rect.left) / rect.width;
      setColumnRatio(Math.min(0.7, Math.max(0.3, next)));
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  return (
    <div
      className="obs-screen"
      style={{ gridTemplateRows: `56px minmax(0, ${stageRatio}fr) minmax(0, ${1 - stageRatio}fr) 38px` }}
    >
      <HudHeader state={state} actions={actions} sessions={sessions} />
      <div className="stage-wrap">
        <PipelineStage
          topology={state.topology}
          nodeStats={state.nodeStats}
          events={state.events}
          services={state.services}
          taxonomy={state.taxonomy}
          filter={state.filter}
          showInternalNodes={state.showInternalNodes}
          layoutMode={state.layoutMode}
          selectedFrameId={state.selectedFrameId}
          frameHops={state.frameHops}
          connection={state.connection}
          replayPlaying={state.replay.playing}
          replaySpeed={state.replay.speed}
          replayCursorMs={state.replay.cursor_ms}
          selectedNodeId={selectedNodeId}
          stageFocused={stageFocused}
          onFilter={actions.setFilter}
          onShowInternal={actions.setShowInternalNodes}
          onLayoutMode={actions.setLayoutMode}
          onSelectFrame={actions.selectFrame}
          onSelectNode={setSelectedNodeId}
          onToggleFreeze={() => {
            if (frozen) {
              if (state.connection === "replay") actions.setReplayPlaying(true);
              else actions.setConnection("live");
              return;
            }
            if (state.connection === "replay") actions.setReplayPlaying(false);
            else actions.setConnection("paused");
          }}
          onToggleFocus={() => setStageRatio(stageFocused ? 0.54 : 0.8)}
        />
        <div className="split-y" role="separator" aria-orientation="horizontal" aria-label="调整舞台高度" onPointerDown={dragRow} />
      </div>
      <div
        className="obs-bottom"
        style={{ gridTemplateColumns: `minmax(0, ${columnRatio}fr) minmax(0, ${1 - columnRatio}fr)` }}
      >
        <TurnWaterfall
          turns={state.turns}
          events={state.events}
          nodes={state.topology.nodes}
          sessionId={state.sessionId}
          selectedTurnId={state.selectedTurnId}
          selectedFrameId={state.selectedFrameId}
          onSelectTurn={actions.selectTurn}
          onSelectFrame={actions.selectFrame}
        />
        <FrameInspector
          events={state.events}
          turns={state.turns}
          topology={state.topology}
          filter={state.filter}
          taxonomy={state.taxonomy}
          selectedFrameId={state.selectedFrameId}
          selectedTurnId={state.selectedTurnId}
          selectedNodeId={selectedNodeId}
          hops={state.selectedFrameId == null ? [] : (state.frameHops[state.selectedFrameId] ?? [])}
          onFilter={actions.setFilter}
          onSelectFrame={actions.selectFrame}
          onClearNode={() => setSelectedNodeId(null)}
        />
        <div
          className="split-x"
          style={{ left: `calc(8px + (100% - 16px) * ${columnRatio} - 4px)` }}
          role="separator"
          aria-orientation="vertical"
          aria-label="调整左右宽度"
          onPointerDown={dragColumn}
        />
      </div>
      <ReplayBar
        active={state.connection !== "live"}
        playing={state.replay.playing && !frozen}
        speed={state.replay.speed}
        cursorMs={state.replay.cursor_ms}
        durationMs={state.replay.duration_ms}
        onTogglePlay={() => {
          if (state.connection === "live") {
            actions.setConnection("replay");
            actions.setReplayPlaying(true);
            return;
          }
          actions.setReplayPlaying(!state.replay.playing);
        }}
        onSpeed={(speed) => {
          if (state.connection === "live") actions.setConnection("replay");
          actions.setReplaySpeed(speed);
        }}
        onScrub={(cursorMs) => {
          if (state.connection === "live" || state.connection === "demo_offline") actions.setConnection("replay");
          actions.setReplayPlaying(false);
          actions.scrub(cursorMs);
        }}
        onLive={() => {
          actions.setReplayPlaying(false);
          actions.setConnection("live");
        }}
      />
    </div>
  );
}
