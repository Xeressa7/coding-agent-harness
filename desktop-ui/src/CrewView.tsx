// The crew view of a task: the leader and one card per part of the task, as they stand. The sidecar pushes
// every change; only the elapsed time of what is still running ticks here.
import { useEffect, useState } from "react";
import { get, post } from "./api";
import { Head, Picture, ROLES, State, type HeadMod, type PictureMod, type Tone } from "./CrewArt";
import { duration, money } from "./crewText";
import { useApp } from "./ctx";
import { L, T } from "./texts";
import type { CrewPart, CrewView as Crew, LeaderState, PartState, Session } from "./types";

/** Above this many parts the cards become rows. */
const MAX_CARDS = 8;

const PART: Record<PartState, { tone: Tone; picture: PictureMod; head: HeadMod }> = {
  waiting: { tone: "hollow", picture: "eyes", head: "eyes" },
  running: { tone: "live", picture: "lit", head: "lit" },
  done: { tone: "ok", picture: "", head: "" },
  failed: { tone: "err", picture: "half", head: "error" },
  stopped: { tone: "muted", picture: "", head: "" },
};

const LEADER: Record<LeaderState, { tone: Tone; picture: PictureMod }> = {
  idle: { tone: "hollow", picture: "" },
  working: { tone: "live", picture: "lit" },
  waiting: { tone: "warn", picture: "lit" },
  done: { tone: "ok", picture: "" },
  failed: { tone: "err", picture: "half" },
  stopped: { tone: "muted", picture: "" },
};

function useNow(ticking: boolean): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!ticking) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [ticking]);
  return now;
}

const since = (running: boolean, startedAt: string | null, fixed: number | null, now: number) =>
  running && startedAt ? Math.max(0, (now - Date.parse(startedAt)) / 1000) : fixed;

const leading = (state: LeaderState) => state === "working" || state === "waiting";

function measure(seconds: number | null, cost: number | null): string {
  return [seconds === null ? "" : duration(seconds), cost === null ? "" : money(cost)].filter(Boolean).join(" · ");
}

/** The one line under a part's title: what it does now, or how it ended. */
function line(part: CrewPart): string {
  if (part.state === "waiting") return "";
  if (part.state === "running") return part.action;
  return part.result || part.action || (part.state === "failed" ? part.subtype : "");
}

export function CrewView({ session }: { session: Session }) {
  const app = useApp();
  const view = app.crews[session.id];
  useEffect(() => {
    if (view) return;
    get<Crew>(`/api/sessions/${session.id}/crew`)
      .then((data) => app.crewLoaded(session.id, data))
      .catch(() => {});
  }, [session.id, view, app]);

  const ticking = Boolean(view && (leading(view.leader.state) || view.totals.running > 0));
  const now = useNow(ticking);
  if (!view) return <div className="cr-page" />;
  const { leader, parts, totals } = view;
  const idle = leader.state === "idle";
  const elapsed = since(leading(leader.state), leader.started_at, leader.elapsed_s, now);
  const uncalled = leader.state === "done" ? ROLES.filter((r) => r !== "main" && !parts.some((p) => p.role === r)) : [];
  const toSetup = () => app.go({ page: "settings" });

  const card = (part: CrewPart, index: number) => {
    const look = PART[part.state];
    const seconds = since(part.state === "running", part.started_at, part.elapsed_s, now);
    const dark = part.state === "waiting";
    return (
      <article key={part.id ?? `${part.call_id}-${index}`} className={`cr-card ${dark ? "dark" : ""} ${part.state === "failed" ? "bk failed" : ""}`}>
        <Picture role={part.role} mod={look.picture} />
        <div className="cr-body">
          <h2>
            <span className="cr-no">{index + 1}</span>
            {part.role_label}
            {part.model && <small className="mono">{part.model}</small>}
          </h2>
          <p className="cr-task">{part.title}</p>
          <p className="cr-line" title={line(part)}>{line(part)}</p>
          {part.denials.length > 0 && <p className="cr-line errc">{T("DESKTOP_CREW_DENIED")}: {[...new Set(part.denials)].join(", ")}</p>}
          <footer>
            <State tone={look.tone} text={part.state_label} />
            {part.background && part.state === "running" && <span className="muted">{T("DESKTOP_CREW_BACKGROUND")}</span>}
            <span className="cr-measure">{measure(seconds, part.cost_usd)}</span>
          </footer>
        </div>
      </article>
    );
  };

  const row = (part: CrewPart, index: number) => {
    const look = PART[part.state];
    const seconds = since(part.state === "running", part.started_at, part.elapsed_s, now);
    return (
      <li key={part.id ?? `${part.call_id}-${index}`} className={`cr-row ${part.state === "waiting" ? "dark" : ""} ${part.state === "failed" ? "bk failed" : ""}`}>
        <Head role={part.role} size={48} mod={look.head} />
        <span className="cr-who">
          <b>
            <span className="cr-no">{index + 1}</span>
            {part.role_label}
          </b>
          <span className="mono">{part.model}</span>
        </span>
        <span className="cr-what">
          <b title={part.title}>{part.title}</b>
          <span title={line(part)}>{line(part)}</span>
        </span>
        <State tone={look.tone} text={part.state_label} />
        <span className="cr-measure">{measure(seconds, part.cost_usd)}</span>
      </li>
    );
  };

  return (
    <div className="cr-page">
      <header className="cr-page-head">
        <h1 title={session.title}>{session.title}</h1>
        {session.running ? (
          <State tone={session.state === "waiting" ? "warn" : "live"} text={L("DESKTOP_TAB_STATE", session.state)} />
        ) : (
          !idle && <State tone={LEADER[leader.state].tone} text={leader.state_label} />
        )}
        {session.steps > 0 && (
          <span className="cr-head-meta">
            {T("DESKTOP_HEAD_STEP")} {session.steps}
            {elapsed !== null && ` · ${duration(elapsed)}`}
          </span>
        )}
        <span className="grow" />
        {session.working && (
          <button type="button" className="stop" onClick={() => void post(`/api/sessions/${session.id}/stop`)}>
            <i aria-hidden="true" />
            {T("NATIVE_STOP")}
          </button>
        )}
      </header>

      <div className="cr">
        {!session.crewOn && (
          <section className="cr-notice bk" role="status">
            <div>
              <strong>{T("DESKTOP_CREW_SESSION_OFF")}</strong>
            </div>
            <button type="button" className="btn primary" onClick={toSetup}>{T("DESKTOP_CREW_TURN_ON")}</button>
          </section>
        )}
        {idle && parts.length === 0 ? (
          <div className="empty">
            <strong>{T("DESKTOP_CREW_EMPTY_TITLE")}</strong>
            <p className="muted">{T("DESKTOP_CREW_EMPTY_TEXT")}</p>
          </div>
        ) : (
          <>
            {view.notes.length > 0 && (
              <ul className="plain cr-notes" role="status">
                {view.notes.map((note) => (
                  <li key={note.text}>
                    <span className="wd" aria-hidden="true" />
                    {note.text}
                  </li>
                ))}
              </ul>
            )}
            <div className="cr-grid">
              <article className={`cr-card leader strip ${leader.state === "waiting" ? "bk asks" : ""} ${leader.state === "failed" ? "bk failed" : ""}`}>
                <Picture role="main" mod={LEADER[leader.state].picture} />
                <div className="cr-body">
                  <h2>
                    {L("ROLE_CREW_LABELS", "main")}
                    {leader.model && <small className="mono">{leader.model}</small>}
                  </h2>
                  <p className="cr-headline">{view.not_split ? T("DESKTOP_CREW_NOT_SPLIT") : leader.headline}</p>
                  {view.not_split && <p className="cr-line">{T("DESKTOP_CREW_NOT_SPLIT_TEXT")}</p>}
                  {leader.state === "waiting" && (
                    <p>
                      <button type="button" className="cr-u" onClick={() => app.go({ page: "session", id: session.id, view: "work" })}>
                        {T("DESKTOP_CREW_ANSWER")}
                      </button>
                    </p>
                  )}
                  <footer>
                    <State tone={LEADER[leader.state].tone} text={leader.state_label} />
                    <span className="cr-measure">{measure(elapsed, leader.cost_usd)}</span>
                  </footer>
                </div>
              </article>
            </div>

            {parts.length > 0 && (
              <>
                <h2 className="cap rule cr-rule">{T("DESKTOP_CREW_PARTS")}</h2>
                {parts.length > MAX_CARDS ? <ol className="plain cr-rows">{parts.map(row)}</ol> : <div className="cr-grid">{parts.map(card)}</div>}
              </>
            )}

            {uncalled.length > 0 && (
              <p className="cr-uncalled">
                <span className="cr-faces">{uncalled.map((r) => <Head key={r} role={r} mod="faded" />)}</span>
                <span>
                  <b>{T("DESKTOP_CREW_UNCALLED")}:</b> {uncalled.map((r) => L("ROLE_CREW_LABELS", r)).join(", ")}.
                </span>
              </p>
            )}

            <footer className="cr-total">
              <span>{leading(leader.state) ? T("DESKTOP_CREW_SO_FAR") : T("DESKTOP_CREW_TOTAL")}</span>
              <b>{measure(elapsed, totals.cost_usd)}</b>
              <span className="grow" />
              <span className="muted">{totals.tally}</span>
            </footer>
          </>
        )}
      </div>
    </div>
  );
}
