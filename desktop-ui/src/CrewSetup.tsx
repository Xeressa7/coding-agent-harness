// Settings > Kadro. No crew until you ask for one; then the proposal to accept or drop; then the
// crew at work. The sidecar says which of these it is, and tells when that changes.
import { useState } from "react";
import { post } from "./api";
import { Head, ROLES } from "./CrewArt";
import { CrewDrawer } from "./CrewDrawer";
import { lost, quota, thinking } from "./crewText";
import { useApp } from "./ctx";
import { L, T } from "./texts";
import type { CrewRole, CrewSetup, Outcome } from "./types";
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

  return (
    <div className="cr cr-setup">
      {data.status === "thinking" ? (
        <p className="cr-comparing muted" role="status">
          <span className="spin" aria-hidden="true" />
          {T("DESKTOP_CREW_COMPARING")}
        </p>
      ) : data.status === "proposed" || data.status === "on" ? (
        <>
          {data.status === "on" && (
            <p className="cr-lead" role="status">
              <span className="lamp" aria-hidden="true" />
              {T("DESKTOP_CREW_ON")}
            </p>
          )}
          <div role="status">
            {proposedBy}
            {data.status === "proposed" && <p className="muted">{T("DESKTOP_CREW_PROPOSAL")}</p>}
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
            {data.status === "on" ? (
              button("off", "DESKTOP_CREW_TURN_OFF", "btn")
            ) : (
              <>
                {button("apply", "DESKTOP_CREW_ACCEPT", "btn primary")}
                {button("propose", "DESKTOP_CREW_AGAIN", "btn")}
                {button("dismiss", "DESKTOP_CREW_CANCEL", "cr-u")}
              </>
            )}
          </div>
        </>
      ) : (
        <>
          <p className="cr-lead">{T("DESKTOP_CREW_INTRO")}</p>
          {ask ? (
            <div role="group" aria-labelledby="cr-plan">
              <p id="cr-plan">{T("DESKTOP_CREW_PLAN_QUESTION").replace("{provider}", L("DESKTOP_CONN_NAMES", ask.provider))}</p>
              <div className="cr-actions">
                {ask.options.map((option) => (
                  <button key={option} type="button" className="chip cr-plan" disabled={sending || busy} onClick={() => void tell(ask.provider, option)}>
                    {option}
                  </button>
                ))}
                <button type="button" className="chip" onClick={() => skip(ask.provider)}>
                  {T("DESKTOP_CREW_PLAN_UNKNOWN")}
                </button>
              </div>
            </div>
          ) : (
            <div className="cr-actions">{button("propose", "DESKTOP_CREW_PROPOSE", "btn primary")}</div>
          )}
        </>
      )}
      {refusal && <p className="cr-status errc" role="alert">{refusal}</p>}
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
