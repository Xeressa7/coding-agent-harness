// The side list of the work area: what the harness did, one line each. A line opens in place (one at
// a time). In Sade the four gauges stand under the list, in Kaput their detail stands beside it.
import { useEffect, useRef } from "react";
import { Gauges, Sections } from "./Gauges";
import type { Mode } from "./mode";
import { T } from "./texts";
import type { Intervention, Meter, Session } from "./types";

/** `open` is the number of the row that is open: the strip and the conversation open rows too. */
export function Ray(props: { session: Session; meter: Meter | null; mode: Mode; open: number | null; onOpen: (n: number | null) => void }) {
  const { session, meter, mode, open, onOpen } = props;
  const rows = useRef<HTMLUListElement>(null);
  const list = [...session.interventions].reverse();
  useEffect(() => {
    if (open !== null) rows.current?.querySelector(".iv-row.open")?.scrollIntoView({ block: "nearest" });
  }, [open]);
  return (
    <aside className="ray" aria-label={T("DESKTOP_TERM_HARNESS_DID")}>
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
      <ul className="iv plain" ref={rows}>
        {list.length === 0 && <li className="iv-empty muted">{T("DESKTOP_RAY_EMPTY")}</li>}
        {list.map((item) => (
          <Row key={item.n} item={item} open={open === item.n} onToggle={() => onOpen(open === item.n ? null : item.n)} />
        ))}
      </ul>
      {mode === "hood" ? <Sections session={session} meter={meter} /> : <Gauges session={session} meter={meter} />}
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
        <span className="num muted">{item.step || T("DESKTOP_RAY_START")}</span>
      </button>
      {open && (
        <div className="iv-open bk">
          <p>{item.summary}</p>
          {item.does && <p className="muted">{item.does}</p>}
          <dl>
            <dt className="cap">{T("DESKTOP_IV_STEP")}</dt>
            <dd className="num">{item.step || T("DESKTOP_RAY_START")}</dd>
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
