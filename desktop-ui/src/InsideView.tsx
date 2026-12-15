// "Kaput": everything the model receives on every step, part by part, with the open layers next
// to it. Closing a layer here changes the fixed load at once, so the cost of each layer is seen.
import { useState } from "react";
import { post } from "./api";
import { Ring, StepLine } from "./Charts";
import { number } from "./Meter";
import { L, T } from "./texts";
import type { Inside, Session } from "./types";
import { Badge, Card, useResource } from "./ui";

export function InsideView({ session }: { session: Session }) {
  const tick = session.messages.length * 2 + (session.running ? 1 : 0);
  const { data, reload } = useResource<Inside>(`/api/sessions/${session.id}/inside`, {}, tick);
  const [busy, setBusy] = useState(false);
  if (!data) return <div className="view-pad" />;

  const toggle = async (name: string) => {
    const open = data.layers.filter((l) => l.on).map((l) => l.name);
    const next = open.includes(name) ? open.filter((n) => n !== name) : [...open, name];
    setBusy(true);
    try {
      await post("/api/settings/layers", { on: next }, { session: session.id });
    } finally {
      setBusy(false);
      reload();
    }
  };

  const biggest = Math.max(1, ...data.sections.map((s) => s.tokens), ...data.tools.map((t) => t.tokens));
  const groups = [...new Set(data.layers.map((l) => l.group))];
  return (
    <div className="view-pad inside">
      <h2>{T("DESKTOP_INSIDE_TITLE")}</h2>
      <p className="muted small">{T("DESKTOP_INSIDE_NOTE")}</p>

      <div className="two">
        <Card title={T("DESKTOP_INSIDE_FIXED")}>
          <p className="big">
            ~{number(data.fixed)} <span className="muted small">{T("DESKTOP_TOKEN_UNIT")}</span>
          </p>
          <p className="muted small">{T("DESKTOP_INSIDE_FIXED_NOTE")}</p>
        </Card>
        <Card title={T("DESKTOP_INSIDE_CONTEXT")}>
          {data.context ? (
            <div className="ring-row">
              {data.context.percent !== null && <Ring gauge={data.context} />}
              <div>
                <p className="big">
                  {data.context.percent === null && number(data.context.used)}
                  <span className="muted small">
                    {data.context.percent !== null && number(data.context.used)}
                    {data.context.window ? ` / ${number(data.context.window)}` : ""} {T("DESKTOP_TOKEN_UNIT")}
                  </span>
                </p>
                {data.context.sentence && <p className="muted small">{data.context.sentence}</p>}
                {data.context.percent === null && <p className="muted small">{T("DESKTOP_INSIDE_CONTEXT_UNKNOWN")}</p>}
                {data.estimated && <p className="muted small">{T("DESKTOP_INSIDE_ESTIMATED")}</p>}
              </div>
            </div>
          ) : (
            <p className="muted small">{T("DESKTOP_INSIDE_CONTEXT_UNKNOWN")}</p>
          )}
        </Card>
      </div>

      <Card title={data.steps.basis === "tokens" ? `${T("DESKTOP_STEPS_TITLE")} · ${L("DESKTOP_STEPS_BASIS", "tokens")}` : T("DESKTOP_STEPS_TITLE")}>
        {data.steps.basis === null ? (
          <p className="muted small">{T("DESKTOP_STEPS_NONE")}</p>
        ) : (
          <>
            <StepLine series={data.steps} />
            {data.steps.peak && <p className="small">{data.steps.peak.label}</p>}
            {data.steps.points.length > 0 && (
              <p className="muted small">
                {T("DESKTOP_STEPS_LAST")}: {data.steps.points[data.steps.points.length - 1]?.n} · {data.steps.points[data.steps.points.length - 1]?.text}
              </p>
            )}
            {data.steps.basis === "tokens" && <p className="muted small">{T("DESKTOP_STEPS_TOKENS_NOTE")}</p>}
          </>
        )}
      </Card>

      <Card title={T("DESKTOP_INSIDE_SECTIONS")}>
        <ul className="plain">
          {data.sections.map((s) => (
            <li key={`${s.kind}-${s.name}`} className="part">
              <div className="row between">
                <span>
                  <Badge>{s.label}</Badge> <strong>{s.name}</strong>
                </span>
                <span className="muted small">~{number(s.tokens)}</span>
              </div>
              <span className="share">
                <span style={{ width: `${(100 * s.tokens) / biggest}%` }} />
              </span>
              <span className="muted small break">{s.source}</span>
            </li>
          ))}
        </ul>
      </Card>

      <Card title={T("DESKTOP_INSIDE_LAYERS")}>
        <p className="muted small">{T("DESKTOP_INSIDE_LAYERS_NOTE")}</p>
        {data.busy && <p className="warn-line">{T("DESKTOP_INSIDE_BUSY")}</p>}
        {groups.map((group) => (
          <div key={group}>
            <ul className="plain">
              {data.layers
                .filter((l) => l.group === group)
                .map((l) => (
                  <li key={l.name} className="item">
                    <label className="row">
                      <input type="checkbox" disabled={data.busy || busy} checked={l.on} onChange={() => void toggle(l.name)} />
                      <strong>{l.title}</strong>
                    </label>
                    <span className="muted small">{l.detail}</span>
                  </li>
                ))}
            </ul>
          </div>
        ))}
      </Card>

      <Card title={T("DESKTOP_INSIDE_TOOLS")}>
        <ul className="plain">
          {data.tools.map((t) => (
            <li key={t.name} className="part">
              <div className="row between">
                <strong className="mono">{t.name}</strong>
                <span className="muted small">~{number(t.tokens)}</span>
              </div>
              <span className="share">
                <span style={{ width: `${(100 * t.tokens) / biggest}%` }} />
              </span>
              <span className="muted small">{t.description}</span>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
