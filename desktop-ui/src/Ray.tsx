// The side list of the work area: what the harness did, one line each. A line opens in place
// (one at a time). In Sade mode four gauges under the list open a window with the detail; in
// Kaput mode the same four sit open in a second column beside the list.
import { useEffect, useRef, useState } from "react";
import { get } from "./api";
import { Gauge, number } from "./Meter";
import { useMode } from "./mode";
import { T } from "./texts";
import type { Intervention, Meter, Session } from "./types";

export function Ray({ session }: { session: Session }) {
  const [open, setOpen] = useState<string>("");
  const [meter, setMeter] = useState<Meter | null>(null);
  const hood = useMode() === "kaput";
  const list = [...session.interventions].reverse();
  // A run streams many updates: the gauges are read again a moment after the last one.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      get<Meter>(`/api/sessions/${session.id}/meter`).then(setMeter).catch(() => setMeter(null));
    }, 600);
    return () => window.clearTimeout(timer);
  }, [session.id, session.state, session.tokens]);
  const gauges = gaugeRows(session, meter);
  const items = (
    <ul className="iv plain">
      {list.length === 0 && <li className="iv-empty muted">{T("DESKTOP_RAY_EMPTY")}</li>}
      {list.map((item) => {
        const key = String(item.n);
        return <Row key={key} item={item} open={open === key} onToggle={() => setOpen(open === key ? "" : key)} />;
      })}
    </ul>
  );
  return (
    <aside className={hood ? "ray hood" : "ray"} aria-label={T("DESKTOP_TERM_HARNESS_DID")}>
      <div className="ray-head">
        <h2 className="cap rule">
          {T("DESKTOP_TERM_HARNESS_DID")}
          {list.length > 0 && (
            <b>
              {list.length} {T("DESKTOP_RAY_TIMES")}
            </b>
          )}
        </h2>
      </div>
      {hood ? (
        <div className="ray-cols">
          {items}
          <div className="ray-sections">
            {gauges.map((g) => (
              <section key={g.id} className="ray-section">
                <h3 className="cap rule">{g.label}</h3>
                <Detail which={g.id} session={session} meter={meter} />
              </section>
            ))}
          </div>
        </div>
      ) : (
        <>
          {items}
          <Gauges session={session} meter={meter} gauges={gauges} />
        </>
      )}
    </aside>
  );
}

function Row({ item, open, onToggle }: { item: Intervention; open: boolean; onToggle: () => void }) {
  return (
    <li className={open ? "iv-row open" : "iv-row"}>
      <button type="button" className="ivh" aria-expanded={open} onClick={onToggle}>
        <span className="wd" aria-hidden="true" />
        <b>{item.title}</b>
        <span className="iv-text" title={item.summary}>
          {item.summary}
        </span>
        <span className="num muted">{item.step}</span>
      </button>
      {open && (
        <div className="iv-open bk">
          <p>{item.summary}</p>
          {item.does && <p className="muted">{item.does}</p>}
          <dl>
            <dt className="cap">{T("DESKTOP_IV_STEP")}</dt>
            <dd className="num">{item.step}</dd>
            {item.facts.map((fact) => (
              <div key={fact.label} className="fact">
                <dt className="cap">{fact.label}</dt>
                <dd>{fact.value}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}
    </li>
  );
}

type Which = "context" | "model" | "cost" | "undo";
type GaugeRow = { id: Which; label: string; value: string };

function gaugeRows(session: Session, meter: Meter | null): GaugeRow[] {
  const none = T("DESKTOP_GAUGE_NONE");
  return [
    { id: "context", label: T("DESKTOP_GAUGE_CONTEXT"), value: meter?.context?.short ?? none },
    { id: "model", label: T("DESKTOP_GAUGE_MODEL"), value: session.models.length ? String(session.models.length) : none },
    { id: "cost", label: T("DESKTOP_GAUGE_COST"), value: meter?.cost || none },
    { id: "undo", label: T("DESKTOP_GAUGE_UNDO"), value: String(session.checkpoints) },
  ];
}

function Gauges({ session, meter, gauges }: { session: Session; meter: Meter | null; gauges: GaugeRow[] }) {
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
        <Gauge gauge={context} wide />
        <p>
          <span className={`tone ${context.tone}`}>{number(context.used)}</span>
          {context.window ? ` / ${number(context.window)}` : ""} {T("DESKTOP_TOKEN_UNIT")} {T("DESKTOP_GAUGE_CONTEXT_USED")}
        </p>
        {context.sentence && <p className="muted">{context.sentence}</p>}
        {meter?.tokens != null && (
          <p className="muted">
            {T("DESKTOP_GAUGE_CONTEXT_SPENT")}: {number(meter.tokens)} {T("DESKTOP_TOKEN_UNIT")}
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
            </span>
          </li>
        ))}
      </ul>
    );
  }
  if (which === "cost") {
    return (
      <>
        {meter?.cost ? <p className="num">{meter.cost}</p> : <p className="muted">{T("DESKTOP_GAUGE_COST_EMPTY")}</p>}
        {meter?.tokens != null && (
          <p className="muted">
            {number(meter.tokens)} {T("DESKTOP_TOKEN_UNIT")}
          </p>
        )}
        {meter && meter.limits.length > 0 && (
          <ul className="plain pop-list">
            {meter.limits.map((limit) => (
              <li key={limit.label} title={limit.resets}>
                <span>{limit.label}</span>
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
