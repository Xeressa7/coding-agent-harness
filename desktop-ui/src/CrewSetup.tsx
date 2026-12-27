// Settings > Kadro: the leader card and the four role cards. Until the layers are open the cards
// show the proposal; after that the crew at work, with the proposal beside it where it differs.
import { useState } from "react";
import { post } from "./api";
import { Head, Picture, ROLES } from "./CrewArt";
import { CrewDrawer } from "./CrewDrawer";
import { quota, thinking } from "./crewText";
import { useApp } from "./ctx";
import { L, T } from "./texts";
import type { CrewChoice, CrewRole, CrewSetup, Outcome } from "./types";
import { useResource } from "./ui";

const differs = (a: CrewChoice, b: CrewChoice) => a.provider !== b.provider || a.model !== b.model;

export function CrewSetupView({ session }: { session: string | undefined }) {
  const app = useApp();
  const tick = app.ticks.crew_setup + app.ticks.connections;
  const { data, failed, reload } = useResource<CrewSetup>("/api/crew", { session }, tick);
  const [editing, setEditing] = useState<CrewRole | null>(null);
  const [status, setStatus] = useState<Outcome | null>(null);
  const [applying, setApplying] = useState(false);
  const busy = Boolean(session && app.sessions[session]?.running);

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

  const off = !data.layers_on;
  const cards = ROLES.flatMap((role) => {
    const current = data.roles.find((r) => r.role === role);
    if (!current) return [];
    const offered = data.proposal[role];
    const changed = offered !== undefined && differs(offered, current);
    // The same model keeps the level it already has.
    const proposed = offered && !changed ? { ...offered, effort: offered.effort ?? current.effort } : offered;
    // A role already as proposed keeps the proposal's sentence: it was accepted, not hand-picked.
    const kept = offered && !changed ? { ...current, why: offered.why } : current;
    return [{ role, current, shown: off && proposed ? proposed : kept, suggestion: !off && changed ? offered : undefined, changed }];
  });
  const offered = Object.keys(data.proposal).length > 0;
  const pending = off ? offered : cards.some((c) => c.changed);

  const accept = async () => {
    setApplying(true);
    setStatus(null);
    try {
      const main = cards.some((c) => c.role === "main" && c.changed);
      setStatus(await post<Outcome>("/api/crew/apply", { main }, { session }));
      app.bump();
    } catch {
      setStatus({ ok: false, text: T("DESKTOP_LINK_LOST") });
    } finally {
      setApplying(false);
      void reload();
    }
  };
  const acceptButton = (
    <button type="button" className="btn primary" disabled={!pending || busy || applying} onClick={() => void accept()}>
      {pending ? T("DESKTOP_CREW_ACCEPT") : T("DESKTOP_CREW_ACCEPTED")}
    </button>
  );

  return (
    <div className="cr">
      <p className="muted cr-sub">{T("DESKTOP_CREW_SUBTITLE")}</p>
      {off && (
        <section className="cr-notice bk" role="status">
          <div>
            <strong>{T("DESKTOP_CREW_OFF_TITLE")}</strong>
            <p className="muted">{offered ? T("DESKTOP_CREW_OFF_TEXT") : T("DESKTOP_CREW_NO_PROPOSAL")}</p>
          </div>
          {offered ? (
            acceptButton
          ) : (
            <button type="button" className="btn primary" onClick={app.connect}>{T("DESKTOP_CONN_DIALOG_OPEN")}</button>
          )}
        </section>
      )}
      {status && <p className={`cr-status ${status.ok ? "muted" : "errc"}`} role="status">{status.text}</p>}

      <div className="cr-grid">
        {cards.map(({ role, shown, suggestion }) => (
          <article key={role} className={`cr-card ${role === "main" ? "leader" : ""}`}>
            <Picture role={role} />
            <div className="cr-body">
              <h2>
                {L("ROLE_CREW_LABELS", role)}
                <small>{L("DESKTOP_CREW_DUTIES", role)}</small>
              </h2>
              <p className="cr-model">{shown.model}</p>
              <p className="cr-meta">
                {shown.provider_label} · {thinking(shown.effort)}
              </p>
              {shown.training && <p><span className="cr-flag">{T("DESKTOP_CREW_TRAINING_TAG")}</span></p>}
              <p className="cr-why">{shown.why}</p>
              {suggestion && (
                <p className="cr-suggest">
                  <span className="wd" aria-hidden="true" />
                  <span>
                    {T("DESKTOP_CREW_SUGGESTED")}: <b>{suggestion.model}</b> · {suggestion.provider_label} · {quota(suggestion)}
                  </span>
                </p>
              )}
              <footer>
                <b>{quota(shown)}</b>
                <button type="button" className="cr-u" onClick={() => setEditing(role)} aria-label={`${L("ROLE_CREW_LABELS", role)} ${T("DESKTOP_CREW_CHANGE_ROLE")}`}>
                  {T("DESKTOP_CREW_CHANGE")}
                </button>
              </footer>
            </div>
          </article>
        ))}
      </div>

      {!off && (
        <div className="cr-actions">
          {acceptButton}
          <span className="muted">{pending ? T("DESKTOP_CREW_ACCEPT_HINT") : T("DESKTOP_CREW_ACCEPTED_HINT")}</span>
        </div>
      )}
      {busy && <p className="muted">{T("CREW_BUSY")}</p>}

      {editing && (
        <CrewDrawer
          role={editing}
          session={session}
          busy={busy}
          current={cards.find((c) => c.role === editing)!.current}
          head={<Head role={editing} size={48} />}
          onClose={() => setEditing(null)}
          onSaved={(outcome) => {
            setEditing(null);
            setStatus(outcome);
            app.bump();
            void reload();
          }}
        />
      )}
    </div>
  );
}
