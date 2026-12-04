import { useEffect, useId, useRef, useState } from "react";
import { Activity } from "lucide-react";
import type {
  ConnectionMode,
  ObservatoryStoreActions,
  ObservatoryStoreState,
  ServiceHealthEntry,
  SessionStatus,
} from "../types/protocol";
import { cx, formatMs, formatRate } from "./format";
import { deriveKpis, foldTurns } from "./model";

export interface SessionChoice {
  session_id: string;
  label: string;
  status: SessionStatus;
}

const LAMP: Record<ConnectionMode, string> = {
  live: "lamp-active",
  paused: "lamp-warn",
  replay: "lamp-replay",
  demo_offline: "lamp-replay",
};

export function HudHeader({
  state,
  actions,
  sessions = [],
}: {
  state: ObservatoryStoreState;
  actions: ObservatoryStoreActions;
  sessions?: SessionChoice[];
}) {
  const turns = foldTurns(state.turns);
  const kpis = deriveKpis(state.events, turns, state.selectedTurnId, state.topology.nodes, state.nodeStats);
  const [openService, setOpenService] = useState<string | null>(null);
  const [popPos, setPopPos] = useState<{ top: number; left: number } | null>(null);
  const healthRef = useRef<HTMLDivElement>(null);
  const selectId = useId();
  useEffect(() => {
    if (!openService) return;
    const close = (event: PointerEvent) => {
      if (!healthRef.current?.contains(event.target as Node)) setOpenService(null);
    };
    window.addEventListener("pointerdown", close);
    return () => window.removeEventListener("pointerdown", close);
  }, [openService]);

  const options = [...sessions];
  if (
    state.subscribeSessionId !== "latest" &&
    !options.some((session) => session.session_id === state.subscribeSessionId)
  ) {
    options.unshift({
      session_id: state.subscribeSessionId,
      label: state.hello?.pipeline_name || state.subscribeSessionId,
      status: "active",
    });
  }
  const visibleServices = state.services.slice(0, 4);
  const hiddenCount = state.services.length - visibleServices.length;
  const opened = state.services.find((service) => service.id === openService) ?? null;

  return (
    <header className="hud">
      <div className="hud-brand">
        <Activity size={16} strokeWidth={1.75} aria-hidden="true" />
        <span className="brand-name">Observatory</span>
        <span className={cx("lamp", state.sessionId ? LAMP[state.connection] : "lamp-idle")} title={state.connection} />
      </div>
      <label className="hud-select" htmlFor={selectId}>
        <span className="sr-only">会话</span>
        <select
          id={selectId}
          value={state.subscribeSessionId}
          onChange={(event) => actions.subscribe(event.target.value, true)}
        >
          <option value="latest">最新会话</option>
          {options.map((session) => (
            <option key={session.session_id} value={session.session_id}>
              {session.label}
            </option>
          ))}
        </select>
      </label>
      <div className="hud-modes" role="group" aria-label="观测模式">
        <button type="button" className="obs-btn" aria-pressed={state.connection === "live"} onClick={() => {
          actions.setReplayPlaying(false);
          actions.setConnection("live");
        }}>
          LIVE
        </button>
        <button type="button" className="obs-btn" aria-pressed={state.connection === "paused"} onClick={() => {
          actions.setReplayPlaying(false);
          actions.setConnection("paused");
        }}>
          PAUSE
        </button>
        <button
          type="button"
          className="obs-btn"
          aria-pressed={state.connection === "demo_offline"}
          onClick={() => {
            actions.setReplayPlaying(false);
            actions.setConnection("live");
            void fetch("/api/v1/demo/start", {
              method: "POST",
              headers: { "content-type": "application/json" },
              body: JSON.stringify({ topology_mode: "linear" }),
            });
          }}
        >
          DEMO
        </button>
      </div>
      <div className="hud-health" ref={healthRef}>
        {visibleServices.map((service) => (
          <ServiceBead
            key={service.id}
            service={service}
            pressed={openService === service.id}
            onToggle={(anchor) => {
              if (openService === service.id) {
                setOpenService(null);
                setPopPos(null);
                return;
              }
              setOpenService(service.id);
              setPopPos(anchor);
            }}
          />
        ))}
        {hiddenCount > 0 ? (
          <button
            type="button"
            className="obs-btn tiny"
            onClick={(event) => {
              if (openService === "__more__") {
                setOpenService(null);
                setPopPos(null);
                return;
              }
              const rect = event.currentTarget.getBoundingClientRect();
              setOpenService("__more__");
              setPopPos({ top: rect.bottom + 8, left: rect.left });
            }}
          >
            +{hiddenCount}
          </button>
        ) : null}
        {opened && popPos ? <ServiceDetail service={opened} pos={popPos} /> : null}
        {openService === "__more__" && popPos ? (
          <div className="health-pop" style={{ top: popPos.top, left: popPos.left }} role="dialog" aria-label="全部外部服务">
            {state.services.map((service) => (
              <button key={service.id} type="button" className="health-line" onClick={() => setOpenService(service.id)}>
                <span className={cx("lamp", `lamp-${service.status}`)} />
                <span>{service.label}</span>
                <span className="num">{service.latency_ms == null ? "—" : `${formatRate(service.latency_ms)}ms`}</span>
              </button>
            ))}
          </div>
        ) : null}
      </div>
      <div className="hud-kpis" aria-label="核心指标">
        <Kpi label="E2E" value={formatMs(kpis.e2eMs)} />
        <Kpi label="STT" value={formatMs(kpis.sttMs)} />
        <Kpi label="LLM" value={formatMs(kpis.llmMs)} />
        <Kpi label="TTS" value={formatMs(kpis.ttsMs)} />
        <Kpi label="FPS" value={formatRate(kpis.fps)} />
      </div>
    </header>
  );
}

function Kpi({ label, value }: { label: string; value: string }) {
  return (
    <div className="kpi">
      <span>{label}</span>
      <b className="num">{value}</b>
    </div>
  );
}

function ServiceBead({
  service,
  pressed,
  onToggle,
}: {
  service: ServiceHealthEntry;
  pressed: boolean;
  onToggle: (anchor: { top: number; left: number }) => void;
}) {
  return (
    <button
      type="button"
      className={cx("bead", pressed && "is-open")}
      aria-pressed={pressed}
      title={`${service.label} ${service.address}`}
      onClick={(event) => {
        const rect = event.currentTarget.getBoundingClientRect();
        onToggle({ top: rect.bottom + 8, left: Math.min(rect.left, window.innerWidth - 256) });
      }}
    >
      <span className={cx("lamp", `lamp-${service.status}`)} />
      <span className="bead-label">{service.label}</span>
    </button>
  );
}

function ServiceDetail({ service, pos }: { service: ServiceHealthEntry; pos: { top: number; left: number } }) {
  return (
    <div className="health-pop" style={{ top: pos.top, left: pos.left }} role="dialog" aria-label={service.label}>
      <strong>{service.label}</strong>
      <span className="num">{service.address}</span>
      <span>HTTP {service.http_status ?? "—"}</span>
      <span className="num">{service.latency_ms == null ? "—" : `${formatRate(service.latency_ms)} ms`}</span>
      {service.detail ? <p>{service.detail}</p> : null}
    </div>
  );
}
