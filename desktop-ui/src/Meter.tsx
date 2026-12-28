// The context bar and the number format shared by the gauges (Ray) and the inside view.
import { T } from "./texts";
import type { ContextGauge } from "./types";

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
