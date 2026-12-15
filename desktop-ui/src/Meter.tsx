// The gauge in a session's title bar: how full the context window is, tokens and cost so far and
// the plan limits. The numbers come from the provider's own count where it has one.
import { useEffect, useState } from "react";
import { get } from "./api";
import { useApp } from "./ctx";
import { T } from "./texts";
import type { ContextGauge, Meter as MeterData, Session } from "./types";

export function Gauge({ gauge, wide }: { gauge: ContextGauge; wide?: boolean }) {
  const width = gauge.percent === null ? 0 : Math.min(100, gauge.percent);
  return (
    <span className={`gauge ${wide ? "wide" : ""}`} role="img" aria-label={`${T("DESKTOP_METER_CONTEXT")} ${gauge.percent ?? ""}`}>
      <span className="gauge-bar">
        <span className={`gauge-fill ${gauge.tone}`} style={{ width: `${width}%` }} />
      </span>
    </span>
  );
}

export function number(value: number): string {
  return value.toLocaleString("tr-TR");
}

export function Meter({ session }: { session: Session }) {
  const app = useApp();
  const [meter, setMeter] = useState<MeterData | null>(null);
  // A run streams many updates: the gauge is read again a moment after the last one.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      get<MeterData>(`/api/sessions/${session.id}/meter`).then(setMeter).catch(() => setMeter(null));
    }, 600);
    return () => {
      window.clearTimeout(timer);
    };
  }, [session.id, session.state, session.tokens]);

  if (!meter) return null;
  const context = meter.context;
  if (!context && meter.tokens === null && meter.limits.length === 0) return null; // nothing to show yet
  return (
    <button type="button" className="meter" title={T("DESKTOP_METER_TIP")} onClick={() => app.go({ page: "session", id: session.id, view: "inside" })}>
      {context && (
        <span className="meter-part">
          <span className="muted">{T("DESKTOP_METER_CONTEXT")}</span>
          {context.percent !== null ? <Gauge gauge={context} /> : null}
          <span className={`tone ${context.tone}`}>{context.percent !== null ? `%${Math.round(context.percent)}` : `${number(context.used)} ${T("DESKTOP_TOKEN_UNIT")}`}</span>
        </span>
      )}
      {meter.tokens !== null && (
        <span className="meter-part muted">
          {number(meter.tokens)} {T("DESKTOP_TOKEN_UNIT")}
          {meter.cost && ` · ${meter.cost}`}
        </span>
      )}
      {meter.limits.slice(0, 2).map((limit) => (
        <span key={limit.label} className="meter-part" title={limit.resets}>
          <span className="muted">{limit.label}</span>
          <span className={`tone ${limit.tone}`}>{limit.percent !== null ? `%${Math.round(limit.percent)}` : limit.detail}</span>
        </span>
      ))}
    </button>
  );
}
