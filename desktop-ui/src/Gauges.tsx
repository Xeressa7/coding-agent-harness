// The numbers of a session: how full the window is, which models answered, what it cost and the way
// back. Sade shows four small gauges that open a window, Kaput shows the four details at once.
import { useEffect, useRef, useState } from "react";
import { get } from "./api";
import { number } from "./Meter";
import { L, T } from "./texts";
import { useRestore } from "./TimelineView";
import type { ContextGauge, Meter, Session, Timeline } from "./types";
import { useResource } from "./ui";

type Which = "context" | "model" | "cost" | "undo";

/** Context, cost and plan limits of a session, read again while it works. */
export function useMeter(session: Session): Meter | null {
  const [meter, setMeter] = useState<{ id: string; value: Meter } | null>(null);
  // A run streams many updates: the gauges are read again a moment after the last one.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      get<Meter>(`/api/sessions/${session.id}/meter`)
        .then((value) => setMeter({ id: session.id, value }))
        .catch(() => setMeter(null));
    }, 600);
    return () => window.clearTimeout(timer);
  }, [session.id, session.state, session.tokens]);
  return meter?.id === session.id ? meter.value : null;
}

/** The four small gauges of Sade: each opens a window with its detail. */
export function Gauges({ session, meter }: { session: Session; meter: Meter | null }) {
  const [which, setWhich] = useState<Which | "">("");
  const box = useRef<HTMLDivElement>(null);
  // One window at a time: a click outside or Esc closes it.
  useEffect(() => {
    if (!which) return;
    const outside = (event: MouseEvent) => {
      if (box.current && !box.current.contains(event.target as Node)) setWhich("");
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setWhich("");
    };
    document.addEventListener("mousedown", outside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("mousedown", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [which]);

  const none = T("DESKTOP_GAUGE_NONE");
  const context = meter?.context ?? null;
  const contextText = context?.short ?? none;
  const gauges: { id: Which; label: string; value: string }[] = [
    { id: "context", label: T("DESKTOP_GAUGE_CONTEXT"), value: contextText },
    { id: "model", label: T("DESKTOP_GAUGE_MODEL"), value: session.models.length ? String(session.models.length) : none },
    { id: "cost", label: T("DESKTOP_GAUGE_COST"), value: meter?.cost ? `${meter.cost}${meter.costPartial ? "+" : ""}` : none },
    { id: "undo", label: T("DESKTOP_GAUGE_UNDO"), value: String(session.checkpoints) },
  ];
  const current = gauges.find((g) => g.id === which);
  return (
    <div className="ray-foot" ref={box}>
      {current && (
        <div className="pop" role="dialog" aria-label={current.label}>
          <h3 className="cap rule">{current.label}</h3>
          <Detail which={current.id} session={session} meter={meter} />
        </div>
      )}
      <div className="gauges">
        {gauges.map((g) => (
          <button key={g.id} type="button" className={which === g.id ? "gauge-btn on" : "gauge-btn"} aria-expanded={which === g.id} onClick={() => setWhich(which === g.id ? "" : g.id)}>
            <span className="cap">{g.label}</span>
            <span className="num">{g.value}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

function Detail({ which, session, meter }: { which: Which; session: Session; meter: Meter | null }) {
  if (which === "context") {
    const context = meter?.context;
    if (!context) return <p className="muted">{T("DESKTOP_GAUGE_NONE")}</p>;
    return (
      <>
        <ContextBar gauge={context} marks={meter?.marks ?? []} />
        <p>
          <span className={`tone ${context.tone}`}>{number(context.used)}</span>
          {context.window ? ` / ${number(context.window)}` : ""} {T("DESKTOP_TOKEN_UNIT")} {T("DESKTOP_GAUGE_CONTEXT_USED")}
        </p>
        {context.sentence && <p className="muted">{context.sentence}</p>}
        {meter?.tokens != null && (
          <p className="muted">
            {T("DESKTOP_GAUGE_CONTEXT_SPENT")}: {number(meter.tokens)}{meter.tokensPartial ? "+" : ""} {T("DESKTOP_TOKEN_UNIT")}
          </p>
        )}
      </>
    );
  }
  if (which === "model") {
    if (session.models.length === 0) return <p className="muted">{T("DESKTOP_GAUGE_MODELS_EMPTY")}</p>;
    return (
      <ul className="plain pop-list">
        {session.models.map((m) => (
          <li key={m.name}>
            <span className="mono">{m.name}</span>
            <span className="num muted">
              {m.calls} {T("DESKTOP_GAUGE_CALLS")}
              {m.cost && ` · ${m.cost}`}
            </span>
          </li>
        ))}
      </ul>
    );
  }
  if (which === "cost") {
    return (
      <>
        {meter?.cost ? <p className="num">{meter.cost}{meter.costPartial ? "+" : ""}</p> : <p className="muted">{T("DESKTOP_GAUGE_COST_EMPTY")}</p>}
        {meter && meter.crew.parts > 0 && (
          <ul className="plain pop-list">
            <li>
              <span>{L("ROLE_CREW_LABELS", "main")}</span>
              <span className="num muted">{meter.leader.cost || T("DESKTOP_GAUGE_NONE")}</span>
            </li>
            <li>
              <span>
                {T("DESKTOP_GAUGE_CREW")} ({meter.crew.parts})
              </span>
              <span className="num muted">{meter.crew.cost || T("DESKTOP_GAUGE_NONE")}</span>
            </li>
          </ul>
        )}
        {meter?.tokens != null && (
          <p className="muted">
            {number(meter.tokens)}{meter.tokensPartial ? "+" : ""} {T("DESKTOP_TOKEN_UNIT")}
          </p>
        )}
        {meter && meter.limits.length > 0 && (
          <ul className="plain pop-list">
            {meter.limits.map((limit) => (
              <li key={limit.label} title={limit.resets}>
                <span>{limit.label}</span>
                {limit.percent !== null && (
                  <span className="quota" aria-hidden="true">
                    <i style={{ width: `${Math.min(100, limit.percent)}%` }} />
                  </span>
                )}
                <span className={`num tone ${limit.tone}`}>{limit.percent !== null ? `%${Math.round(limit.percent)}` : limit.detail}</span>
              </li>
            ))}
          </ul>
        )}
      </>
    );
  }
  return (
    <>
      <p>
        {T("DESKTOP_GAUGE_UNDO_COUNT")}: <b className="num">{session.checkpoints}</b>
      </p>
      <p className="muted">{T("DESKTOP_GAUGE_UNDO_HOW")}</p>
    </>
  );
}

/** Kaput: the same four details, open beside the list. */
export function Sections({ session, meter }: { session: Session; meter: Meter | null }) {
  const parts: { id: Which; title: string; right?: string }[] = [
    { id: "context", title: T("DESKTOP_HOOD_CONTEXT"), right: meter?.context?.short },
    { id: "model", title: T("DESKTOP_HOOD_MODELS") },
    { id: "cost", title: T("DESKTOP_HOOD_COST") },
    { id: "undo", title: T("DESKTOP_HOOD_UNDO") },
  ];
  return (
    <div className="secs">
      {parts.map((part) => (
        <section key={part.id} aria-label={part.title}>
          <header>
            <h3 className="cap rule">{part.title}</h3>
            {part.right && <span className="num">{part.right}</span>}
          </header>
          {part.id === "undo" ? <UndoPoints session={session} /> : <Detail which={part.id} session={session} meter={meter} />}
        </section>
      ))}
    </div>
  );
}

/** The window as a bar, with a tick where an open layer steps in by itself. */
function ContextBar({ gauge, marks }: { gauge: ContextGauge; marks: Meter["marks"] }) {
  return (
    <div className="ctxbar" role="img" aria-label={`${T("DESKTOP_METER_CONTEXT")} ${gauge.short}`}>
      <span className="track">
        <i className={gauge.tone} style={{ width: `${Math.min(100, gauge.percent ?? 0)}%` }} />
      </span>
      {marks.map((mark) => (
        <span key={mark.layer} className="tick" style={{ left: `${mark.percent}%` }}>
          <span>{mark.label}</span>
        </span>
      ))}
    </div>
  );
}

const POINTS = 5; // the newest ones; the timeline has them all

function UndoPoints({ session }: { session: Session }) {
  const { data, reload } = useResource<Timeline>(`/api/sessions/${session.id}/timeline`, { at: `${session.state}-${session.checkpoints}` });
  const [message, setMessage] = useState("");
  const [dialog, restore] = useRestore(session.id, (text) => {
    setMessage(text);
    reload();
  });
  if (!data) return null;
  if (!data.available) return <p className="muted">{T("DESKTOP_TIMELINE_OFF")}</p>;
  if (data.busy) return <p className="muted">{T("DESKTOP_HOOD_UNDO_BUSY")}</p>;
  const points = [...data.steps].reverse().slice(0, POINTS);
  return (
    <>
      {dialog}
      {message && <p className="muted">{message}</p>}
      {data.note && <p className="muted">{data.note}</p>}
      {points.length === 0 && !data.note && <p className="muted">{T("DESKTOP_HOOD_UNDO_NONE")}</p>}
      <ul className="plain undo">
        {points.map((point) => (
          <li key={point.index}>
            <span className="undo-name" title={point.label}>
              {point.label}
            </span>
            <span className="num muted">
              {[point.time, `${point.files.length} ${T("DESKTOP_HOOD_FILES")}`].filter(Boolean).join(" · ")}
            </span>
            <button type="button" className="btn sm ghost" onClick={() => void restore(point.index, point.restoreText)}>
              {T("DESKTOP_TERM_RESTORE")}
            </button>
          </li>
        ))}
      </ul>
    </>
  );
}
