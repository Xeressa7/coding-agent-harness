// Settings > Kadro: who has which job and the draft to change it (CrewAdvise), or a model's proposal
// to accept or drop. The sidecar says which of these it is, and tells when that changes.
import { useEffect, useState } from "react";
import { post } from "./api";
import { CrewAdvise, full, type Send } from "./CrewAdvise";
import { Head, ROLES } from "./CrewArt";
import { CrewDrawer } from "./CrewDrawer";
import { lost, quota, thinking } from "./crewText";
import { useApp } from "./ctx";
import { L, T } from "./texts";
import type { AdvisePanel, AdviseReply, CrewRole, CrewSetup, Outcome } from "./types";
import { useResource } from "./ui";

const UNSURE = "openhood.crew.plan-unknown";

export function CrewSetupView({ session }: { session: string | undefined }) {
  const app = useApp();
  const tick = app.ticks.crew_setup + app.ticks.connections;
  const { data, failed, reload } = useResource<CrewSetup>("/api/crew", { session }, tick);
  const [editing, setEditing] = useState<CrewRole | null>(null);
  const [status, setStatus] = useState<Outcome | null>(null);
  const [sending, setSending] = useState(false);
  // "Bilmiyorum" is remembered in this window only: the sidecar has nothing to record.
  const [unsure, setUnsure] = useState<string[]>(() => JSON.parse(localStorage.getItem(UNSURE) ?? "[]") as string[]);
  const busy = Boolean(session && app.sessions[session]?.working);
  // The state that came with the last answer, until the next read of the page.
  const [panel, setPanel] = useState<AdvisePanel | null>(null);
  useEffect(() => setPanel(null), [data]);
  // The page itself is read offline: the model lists and plan windows are asked for once.
  const [read, setRead] = useState<string | null>(null);
  const here = session ?? "";
  useEffect(() => {
    let left = false;
    post("/api/crew/advise/refresh", {}, { session })
      .catch(() => undefined)
      .then(() => reload())
      .finally(() => {
        if (!left) setRead(here);
      });
    return () => {
      left = true;
    };
  }, [here, session, reload]);
  const [asking, setAsking] = useState(false);
  const [opening, setOpening] = useState(false);

  if (!data) {
    return failed ? (
      <p className="note err" role="alert">
        {T("DESKTOP_CREW_FAILED")}{" "}
        <button type="button" className="cr-u" onClick={() => void reload()}>{T("DESKTOP_CREW_RETRY")}</button>
      </p>
    ) : (
      <p className="muted" role="status">{T("DESKTOP_CREW_LOADING")}</p>
    );
  }

  const act = async (path: "propose" | "apply" | "dismiss" | "off") => {
    setSending(true);
    setStatus(null);
    try {
      const reply = await post<Outcome>(`/api/crew/${path}`, {}, { session });
      // What went well shows as the next state of the page: only a refusal needs words.
      if (!reply.ok) setStatus(reply);
      app.bump();
      await reload();
    } catch (e) {
      setStatus({ ok: false, text: lost(e) });
    } finally {
      setSending(false);
    }
  };
  const send: Send = async (path, body) => {
    setSending(true);
    setStatus(null);
    setOpening(false);
    try {
      const reply = await post<AdviseReply>(`/api/crew/${path}`, body, { session });
      if (!reply.ok) setStatus(reply);
      if (reply.panel) setPanel(reply.panel);
      else await reload();
      if (path === "role" || path === "advise/apply") app.bump();
      return reply;
    } catch (e) {
      setStatus({ ok: false, text: lost(e) });
      return null;
    } finally {
      setSending(false);
    }
  };
  // A saved crew that was turned off comes back as it is, through the same check.
  const reopen = async () => {
    if ((await send("advise/reset", {}))?.ok) setOpening(!(await send("advise/apply", { include_main: false }))?.ok);
  };
  const fresh = async () => {
    const now = data.panel.roles.find((r) => r.role === "main")?.now;
    if ((await send("advise/clear", { role: "" }))?.ok && now) await send("advise/draft", { role: "main", value: full(now) });
  };
  const button = (path: "propose" | "apply" | "dismiss" | "off", text: string, kind: "btn primary" | "btn" | "cr-u") => (
    <button type="button" className={kind} disabled={sending || busy} onClick={() => void act(path)}>
      {T(text)}
    </button>
  );
  const tell = async (provider: string, plan: string) => {
    setSending(true);
    setStatus(null);
    try {
      const reply = await post<Outcome>("/api/crew/plan", { provider, plan }, { session });
      if (!reply.ok) setStatus(reply);
      await reload();
    } catch (e) {
      setStatus({ ok: false, text: lost(e) });
    } finally {
      setSending(false);
    }
  };
  const skip = (provider: string) => {
    const next = [...unsure, provider];
    localStorage.setItem(UNSURE, JSON.stringify(next));
    setUnsure(next);
  };
  // One question at a time, and only before a proposal is asked for.
  const ask = (data.plans ?? []).find((p) => p.plan === null && !unsure.includes(p.provider));
  const proposedBy = data.proposed_by && (
    <p className="cr-lead">{T("DESKTOP_CREW_PROPOSED_BY").replace("{model}", data.proposed_by.model)}</p>
  );
  const refusal = status?.text || data.error;
  const rows = ROLES.flatMap((role) => data.roles.filter((r) => r.role === role));
  const edited = rows.find((r) => r.role === editing);

  const on = data.status === "on";
  const shown = panel ?? data.panel;
  const locked = sending || busy;
  const alert = refusal && <p className="cr-status errc" role="alert">{refusal}</p>;

  return (
    <div className="cr cr-setup">
      {data.status === "thinking" ? (
        <p className="cr-comparing muted" role="status">
          <span className="spin" aria-hidden="true" />
          {T("DESKTOP_CREW_COMPARING")}
        </p>
      ) : data.status === "proposed" ? (
        <>
          <div role="status">
            {proposedBy}
            <p className="muted">{T("DESKTOP_CREW_PROPOSAL")}</p>
          </div>
          <ul className="plain cr-crew">
            {rows.map((row) => (
              <li key={row.role}>
                <div className="cr-crew-head">
                  <Head role={row.role} size={48} />
                  <h2>{L("ROLE_CREW_LABELS", row.role)}</h2>
                </div>
                <p className="cr-model">{row.model}</p>
                <p className="muted">
                  {row.provider_label} · {thinking(row.effort)}
                </p>
                {row.training && <p><span className="cr-flag">{T("DESKTOP_CREW_TRAINING_TAG")}</span></p>}
                <p className="cr-reason">{row.reason}</p>
                {row.fallback && (
                  <p className="cr-fallback muted" title={row.fallback.reason}>
                    {T("DESKTOP_CREW_FALLBACK").replace("{model}", row.fallback.model)}
                  </p>
                )}
                <footer>
                  <span className="cr-measure">{quota(row)}</span>
                  <button type="button" className="cr-u" onClick={() => setEditing(row.role)} aria-label={`${L("ROLE_CREW_LABELS", row.role)} ${T("DESKTOP_CREW_CHANGE_ROLE")}`}>
                    {T("DESKTOP_CREW_CHANGE")}
                  </button>
                </footer>
              </li>
            ))}
          </ul>
          <div className="cr-actions">
            {button("apply", "DESKTOP_CREW_ACCEPT", "btn primary")}
            {button("propose", "DESKTOP_CREW_AGAIN", "btn")}
            {button("dismiss", "DESKTOP_CREW_CANCEL", "cr-u")}
          </div>
        </>
      ) : (
        <>
          <div className="cr-adv-head">
            <div role="status">
              <p className="cr-lead">
                {on && <span className="lamp" aria-hidden="true" />}
                {T(on ? "DESKTOP_CREW_ON" : shown.saved ? "DESKTOP_ADVISE_SAVED" : "DESKTOP_ADVISE_ALONE")}
              </p>
              {on && data.proposed_by && <p className="muted">{T("DESKTOP_CREW_PROPOSED_BY").replace("{model}", data.proposed_by.model)}</p>}
              <p className="muted">{T("DESKTOP_ADVISE_HOW")}</p>
            </div>
            <div className="cr-actions">
              {on && button("off", "DESKTOP_CREW_TURN_OFF", "cr-u")}
              {!on && shown.saved && (
                <>
                  {shown.draft.changes === 0 && !opening && (
                    <button type="button" className="cr-u" disabled={locked} title={T("DESKTOP_ADVISE_FRESH_TIP")} onClick={() => void fresh()}>
                      {T("DESKTOP_ADVISE_FRESH")}
                    </button>
                  )}
                  <button type="button" className="btn" disabled={locked} onClick={() => void reopen()}>
                    {T("DESKTOP_CREW_TURN_ON")}
                  </button>
                </>
              )}
              <button type="button" className="btn" disabled={locked} title={T("DESKTOP_ADVISE_ASK")} onClick={() => (ask && !asking ? setAsking(true) : void act("propose"))}>
                {T("DESKTOP_CREW_PROPOSE")}
              </button>
            </div>
          </div>
          {asking && ask && (
            <div role="group" aria-labelledby="cr-plan">
              <p id="cr-plan">{T("DESKTOP_CREW_PLAN_QUESTION").replace("{provider}", L("DESKTOP_CONN_NAMES", ask.provider))}</p>
              <div className="cr-actions">
                {ask.options.map((option) => (
                  <button key={option} type="button" className="chip cr-plan" disabled={locked} onClick={() => void tell(ask.provider, option)}>
                    {option}
                  </button>
                ))}
                <button type="button" className="chip" onClick={() => skip(ask.provider)}>
                  {T("DESKTOP_CREW_PLAN_UNKNOWN")}
                </button>
              </div>
            </div>
          )}
          {alert}
          <CrewAdvise panel={shown} reasons={data.proposed_by ? data.roles : []} reading={read !== here} locked={locked} opening={opening} send={send} onFresh={() => void fresh()} />
        </>
      )}
      {(data.status === "thinking" || data.status === "proposed") && alert}
      {busy && <p className="muted">{T("CREW_BUSY")}</p>}

      {edited && (
        <CrewDrawer
          role={edited.role}
          session={session}
          busy={busy}
          current={edited}
          head={<Head role={edited.role} size={48} />}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            setStatus(null);
            app.bump();
            void reload();
          }}
        />
      )}
    </div>
  );
}
