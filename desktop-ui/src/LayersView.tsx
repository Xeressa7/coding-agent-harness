// Layers: every part of the harness that can be taken out, in the order a request meets them. A
// switch only marks a change, the bar at the bottom applies all of them together. The selected
// layer explains itself on the right, with what an experiment on this computer measured, if any.
import { useState } from "react";
import { post } from "./api";
import { useApp } from "./ctx";
import "./layers.css";
import { StepLine } from "./TasksView";
import { L, T } from "./texts";
import type { LayerRow, Layers, Measured } from "./types";
import { Button, useResource } from "./ui";

interface Draft {
  pack: string;
  on: string[];
}

export function LayersView() {
  const app = useApp();
  const session = app.front && app.sessions[app.front] ? app.front : undefined; // the session in front
  const working = session ? app.sessions[session]?.working : false;
  const { data, reload } = useResource<Layers>("/api/layers", { session }, app.ticks.home + app.ticks.project + (working ? 1 : 0));
  const [draft, setDraft] = useState<Draft | null>(null);
  const [picked, setPicked] = useState("");
  const [failed, setFailed] = useState("");
  const [saving, setSaving] = useState(false);
  if (!data) return <div className="page" />;

  const rows = data.groups.flatMap((g) => g.rows);
  const saved: Draft = { pack: data.pack, on: rows.filter((r) => r.on).map((r) => r.name) };
  const now = data.busy ? saved : (draft ?? saved);
  const same = (a: Draft, b: Draft) => a.pack === b.pack && a.on.length === b.on.length && a.on.every((n) => b.on.includes(n));
  const inPack = (name: string) => data.packs.find((p) => p.name === name)?.on ?? [];

  const toggle = (row: LayerRow) => {
    setDraft({ ...now, on: now.on.includes(row.name) ? now.on.filter((n) => n !== row.name) : [...now.on, row.name] });
    setPicked(row.name);
  };
  // Another pack keeps what was changed against the old one; the rest is the new pack's own.
  const usePack = (pack: string) => {
    const changed = rows.filter((r) => now.on.includes(r.name) !== inPack(now.pack).includes(r.name)).map((r) => r.name);
    setDraft({ pack, on: rows.map((r) => r.name).filter((n) => inPack(pack).includes(n) !== changed.includes(n)) });
  };
  const apply = async () => {
    setSaving(true);
    try {
      const reply = await post<{ ok: boolean; text: string }>("/api/settings/layers", now, { session });
      setFailed(reply.ok ? "" : reply.text);
      if (!reply.ok) return;
      await reload();
      setDraft(null);
    } catch {
      setFailed(T("DESKTOP_LINK_LOST"));
    } finally {
      setSaving(false);
    }
  };

  const added = rows.filter((r) => now.on.includes(r.name) && !r.on);
  const removed = rows.filter((r) => !now.on.includes(r.name) && r.on);
  const changes = [...(now.pack === saved.pack ? [] : [`${T("DESKTOP_LAYERS_PACK")} ${now.pack}`]), ...added.map((r) => `+ ${r.title}`), ...removed.map((r) => `− ${r.title}`)];
  const resets = now.pack !== saved.pack || [...added, ...removed].some((r) => r.effect === "prompt");
  const selected = rows.find((r) => r.name === picked);
  const columns = [data.groups.slice(0, 2), data.groups.slice(2)];
  return (
    <div className="page layers">
      <header className="ly-head">
        <div>
          <h1>{T("DESKTOP_NAV_LAYERS")}</h1>
          <p className="t2">
            {T("DESKTOP_LAYERS_LEAD")} {data.now}
          </p>
          {data.busy && <p className="note small">{T("DESKTOP_LAYERS_BUSY")}</p>}
          {failed && <p className="note err" role="alert">{failed}</p>}
        </div>
        <div className="packs">
          <div className="pack-tabs" role="group" aria-label={T("DESKTOP_LAYERS_PACK")}>
            {data.packs.map((p) => (
              <button key={p.name} type="button" aria-pressed={p.name === now.pack} disabled={data.busy} title={p.note} onClick={() => usePack(p.name)}>
                {p.name}
              </button>
            ))}
          </div>
          <span className="t2">{data.packs.find((p) => p.name === now.pack)?.note}</span>
        </div>
        <Button kind="ghost" disabled={data.busy || same(now, data.default)} onClick={() => setDraft({ ...data.default })}>
          {T("DESKTOP_LAYERS_RESET")}
        </Button>
      </header>
      <div className="ly">
        <div className="lgroups">
          {columns.map((groups, i) => (
            <div key={i}>
              {groups.map((group) => (
                <section key={group.key}>
                  <h2 className="cap rule">
                    <b>{group.label}</b>
                    <span>{group.note}</span>
                  </h2>
                  {group.rows.map((row) => {
                    const on = now.on.includes(row.name);
                    const differs = on !== data.default.on.includes(row.name);
                    return (
                      <div key={row.name} className={`lrow ${on ? "" : "off"} ${row.name === picked ? "bk on" : ""}`}>
                        <button type="button" className="sw" role="switch" aria-checked={on} aria-label={row.title} disabled={data.busy} onClick={() => toggle(row)} />
                        <button type="button" className="lpick" aria-pressed={row.name === picked} onClick={() => setPicked(row.name === picked ? "" : row.name)}>
                          <span className="lt">{row.title}</span>
                          <span className="ld">{row.detail}</span>
                        </button>
                        {differs && <span className="lamp" role="img" aria-label={T("DESKTOP_LAYERS_DIFFERS")} title={T("DESKTOP_LAYERS_DIFFERS")} />}
                      </div>
                    );
                  })}
                </section>
              ))}
            </div>
          ))}
        </div>
        <aside className="lside" aria-label={T("DESKTOP_LAYERS_SELECTED")}>
          <h2 className="cap rule">{T("DESKTOP_LAYERS_SELECTED")}</h2>
          {selected ? (
            <Selected row={selected} on={now.on.includes(selected.name)} measured={data.measured[selected.name]} stages={data.stages} />
          ) : (
            <div className="lnone">
              <div className="hatch" aria-hidden="true" />
              <p>
                <b>{T("DESKTOP_LAYERS_NONE")}</b> {T("DESKTOP_LAYERS_NONE_TEXT")}
              </p>
            </div>
          )}
        </aside>
      </div>
      {changes.length > 0 && (
        <div className="pend" role="status">
          <span className="ptext">
            <b>
              {changes.length} {T("DESKTOP_LAYERS_CHANGES")}
            </b>{" "}
            {changes.join(", ")} <span className="t2">{L("DESKTOP_LAYERS_PENDING", resets ? "prompt" : "runtime")}</span>
          </span>
          <Button kind="ghost" disabled={saving} onClick={() => setDraft(null)}>
            {T("DESKTOP_LAYERS_CANCEL")}
          </Button>
          <Button kind="primary" disabled={saving} onClick={() => void apply()}>
            {T("DESKTOP_LAYERS_APPLY")}
          </Button>
        </div>
      )}
    </div>
  );
}

function Selected({ row, on, measured, stages }: { row: LayerRow; on: boolean; measured: Measured | undefined; stages: Layers["stages"] }) {
  return (
    <>
      <div className="ltop">
        <div className="lname">
          <h3>{row.title}</h3>
          <span className={`tag ${on ? "run" : ""}`}>
            <span className={`lamp ${on ? "" : "off"}`} />
            {L("DESKTOP_LAYERS_STATE", on ? "on" : "off")}
          </span>
        </div>
        <p>{row.long}</p>
        <p className="t2 small">
          <span className="mono">{row.name}</span>
          {[L("DESKTOP_LAYERS_EFFECT", row.effect), row.seen].filter(Boolean).map((text) => ` · ${text}`)}
        </p>
      </div>
      {row.name === "design_guide" ? <Stages stages={stages} /> : measured ? <Result data={measured} /> : <p className="t2">{T("DESKTOP_LAYERS_UNMEASURED")}</p>}
      {row.command && (
        <div>
          <h4 className="cap rule">{T("DESKTOP_LAYERS_COMMAND")}</h4>
          <code className="cmdline">{row.command}</code>
          <p className="t2 small">{T("DESKTOP_LAYERS_COMMAND_NOTE")}</p>
        </div>
      )}
    </>
  );
}

function Stages({ stages }: { stages: Layers["stages"] }) {
  return (
    <div>
      <h4 className="cap rule">{T("DESKTOP_LAYERS_STAGES")}</h4>
      {stages.map(([code, name, who, what]) => (
        <div key={code} className="stage">
          <span className="mono">{code}</span>
          <b>{name}</b>
          <span className={who === "harness" ? "hx" : ""}>{who}</span>
          <span>{what}</span>
        </div>
      ))}
    </div>
  );
}

const ARMS = ["off", "on"] as const;

function Result({ data }: { data: Measured }) {
  return (
    <>
      <div>
        <h4 className="cap rule">{T("DESKTOP_LAYERS_SUCCESS")}</h4>
        {ARMS.map((arm) => (
          <div key={arm} className={`wrow ${arm}`}>
            <span>{L("DESKTOP_LAYERS_ARMS", arm)}</span>
            <div className="wtrack">
              <span className="rng" style={{ left: `${data[arm].low}%`, width: `${data[arm].high - data[arm].low}%` }} />
              <span className="pt" style={{ left: `${data[arm].rate}%` }} />
            </div>
            <span className="mono">
              <b>%{data[arm].rate}</b> {data[arm].low}–{data[arm].high}
            </span>
          </div>
        ))}
        <div className="waxis" aria-hidden="true">
          {[0, 25, 50, 75, 100].map((n) => (
            <span key={n}>%{n}</span>
          ))}
        </div>
        <p className="t2 small">{data.line}</p>
        <p>
          <b>{data.verdict}</b> <span className="t2">{data.why}</span>
        </p>
      </div>
      <table className="mtab">
        <thead>
          <tr>
            <th />
            {ARMS.map((arm) => (
              <th key={arm}>{L("DESKTOP_LAYERS_ARMS", arm)}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data.rows.map(([name, off, on]) => (
            <tr key={name}>
              <td>{name}</td>
              <td>{off}</td>
              <td>{on}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div>
        <h4 className="cap rule">
          <span className="ptask" title={data.task}>
            {T("DESKTOP_LAYERS_PAIR")} · {data.task}
          </span>
        </h4>
        {ARMS.map((arm) => (
          <div key={arm} className="prun">
            <span>{L("DESKTOP_LAYERS_ARMS", arm)}</span>
            <StepLine task={data.pair[arm]} />
            <span>{data.pair[arm].outcome}</span>
          </div>
        ))}
      </div>
    </>
  );
}
