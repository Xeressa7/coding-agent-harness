// Two small charts drawn as plain SVG (no library): the ring of context fullness and the line of
// what each step used. Colours come from the theme's variables through classes.
import { T } from "./texts";
import type { ContextGauge, StepSeries } from "./types";

export function Ring({ gauge }: { gauge: ContextGauge }) {
  const percent = Math.max(0, Math.min(100, gauge.percent ?? 0));
  return (
    <svg className="ring" viewBox="0 0 36 36" role="img" aria-label={`${T("DESKTOP_INSIDE_CONTEXT")} %${Math.round(percent)}`}>
      <circle className="ring-track" cx="18" cy="18" r="15.9155" />
      <circle className={`ring-fill ${gauge.tone}`} cx="18" cy="18" r="15.9155" strokeDasharray={`${percent} ${100 - percent}`} transform="rotate(-90 18 18)" />
      <text x="18" y="21" textAnchor="middle" className="ring-text">
        %{Math.round(percent)}
      </text>
    </svg>
  );
}

export function StepLine({ series }: { series: StepSeries }) {
  const points = series.points;
  const top = Math.max(...points.map((p) => p.value), 0) || 1;
  const x = (index: number) => (points.length === 1 ? 50 : (index / (points.length - 1)) * 100);
  const y = (value: number) => 90 - (value / top) * 80; // 10..90: the line never touches the edge
  const peak = series.peak ? points.findIndex((p) => p.n === series.peak?.n) : -1;
  return (
    <div className="stepline">
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label={T("DESKTOP_STEPS_TITLE")}>
        {points.length > 1 && <polyline points={points.map((p, i) => `${x(i)},${y(p.value)}`).join(" ")} />}
      </svg>
      {points.map((p, i) => (
        <span key={p.n} className={`stepline-dot ${i === peak ? "peak" : ""}`} style={{ left: `${x(i)}%`, top: `${y(p.value)}%` }} title={`${p.n} · ${p.text}`} />
      ))}
    </div>
  );
}
