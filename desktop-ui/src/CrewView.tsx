// The crew view of a task: the leader, then how the work unfolded from top to bottom, each hand-out
// as a round of part cards. The sidecar pushes every change; only running time ticks here.
import { useEffect, useRef, useState, type ReactNode } from "react";
import { get, post } from "./api";
import { Head, Picture, ROLES, State, type HeadMod, type PictureMod, type Tone } from "./CrewArt";
import { duration, money, thinking } from "./crewText";
import { useApp } from "./ctx";
import { Markdown } from "./markdown";
import { L, T } from "./texts";
import { Icon, useResource } from "./ui";
import { VERB_ICON } from "./verbs";
import type { CrewPart, CrewView as Crew, LeaderState, PartState, Session } from "./types";

/** A hand-out of more parts than this is shown as rows. */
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

const who = (model: string | null, provider: string, effort: string | null) =>
  [model, provider, model ? thinking(effort) : ""].filter(Boolean).join(" · ");

/** A long text, a few lines until asked for all. */
function Folded({ text, children }: { text: string; children: ReactNode }) {
  const [all, setAll] = useState(false);
  const long = text.length > 280 || text.split("\n").length > 4;
  return (
    <>
      <div className={long && !all ? "clamped" : ""}>{children}</div>
      {long && (
        <button type="button" className="cr-u" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? T("DESKTOP_CREW_LESS") : T("DESKTOP_CREW_MORE")}
        </button>
      )}
    </>
  );
}

/** What the part did, one line per action. */
function Trail({ trail }: { trail: CrewPart["trail"] }) {
  if (trail.rows.length === 0) return null;
  return (
    <>
      <h3 className="cap">{T("DESKTOP_CREW_STEPS")}</h3>
      {trail.cut && <p className="muted">{trail.cut}</p>}
      <ol className="plain cr-trail">
        {trail.rows.map((step, index) => (
          <li key={index} className={step.bad ? "bad" : ""}>
            <Icon name={VERB_ICON[step.verb] ?? "exec"} size={16} />
            <b>{step.label}</b>
            <span className="mono">{step.target}</span>
          </li>
        ))}
      </ol>
      {trail.note && <p className="muted">{trail.note}</p>}
    </>
  );
}

/** What a part was asked, what it did, what it answered and what it was refused. */
function Detail({ part }: { part: CrewPart }) {
  const reply = part.answer || part.result;
  // The newest step stays in view while the part runs, unless the reader scrolled up.
  const box = useRef<HTMLElement>(null);
  const atEnd = useRef(true);
  const newest = JSON.stringify(part.trail.rows.at(-1));
  useEffect(() => {
    if (part.state === "running" && atEnd.current && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [part.state, newest]);
  const scrolled = () => {
    const el = box.current;
    if (el) atEnd.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  };
  return (
    <section ref={box} onScroll={scrolled} className="cr-detail" aria-label={`${part.role_label}: ${part.title}`}>
      {part.asked && (
        <>
          <h3 className="cap">{T("DESKTOP_CREW_ASKED")}</h3>
          <Folded text={part.asked}>
            <p className="cr-asked">{part.asked}</p>
          </Folded>
        </>
      )}
      <Trail trail={part.trail} />
      <h3 className="cap">{T("DESKTOP_CREW_REPLY")}</h3>
      {reply ? <Markdown text={reply} /> : <p className="muted">{T("DESKTOP_CREW_NO_REPLY")}</p>}
      {part.denials.length > 0 && (
        <p className="errc">
          {T("DESKTOP_CREW_DENIED")}: {[...new Set(part.denials)].join(", ")}
        </p>
      )}
    </section>
  );
}

/** The leader's closing words. */
function Conclusion({ text }: { text: string }) {
  return (
    <div className="cr-end">
      <h2 className="cap">{T("DESKTOP_CREW_CONCLUSION")}</h2>
      <Folded text={text}>
        <Markdown text={text} />
      </Folded>
    </div>
  );
}

export function CrewView({ session }: { session: Session }) {
  const app = useApp();
  const latest = app.crews[session.id];
  useEffect(() => {
    if (latest) return;
    get<Crew>(`/api/sessions/${session.id}/crew`)
      .then((data) => app.crewLoaded(session.id, data))
      .catch(() => {});
  }, [session.id, latest, app]);

  // null follows the newest task; a number stays on an earlier one.
  const [picked, setPicked] = useState<number | null>(null);
  const [open, setOpen] = useState("");
  useEffect(() => {
    setPicked(null);
    setOpen("");
  }, [session.id]);
  const { data: earlier } = useResource<Crew>(picked === null ? null : `/api/sessions/${session.id}/crew`, { task: picked === null ? undefined : String(picked) }, latest?.tasks.length ?? 0);
  const view = picked === null ? latest : (earlier ?? undefined);

  const running = picked === null && Boolean(latest && (leading(latest.leader.state) || latest.totals.running > 0));
  const now = useNow(running);
  // The newest hand-out stays in view while the task runs.
  const tail = useRef<HTMLDivElement>(null);
  const entries = latest?.flow.length ?? 0;
  useEffect(() => {
    if (running) tail.current?.scrollIntoView({ block: "nearest" });
  }, [running, entries]);

  if (!view) return <div className="cr-page" />;
  const { leader, parts, totals, flow } = view;
  const current = picked === null;
  const idle = leader.state === "idle";
  const busy = current && leading(leader.state);
  const elapsed = since(busy, leader.started_at, leader.elapsed_s, now);
  const uncalled = leader.state === "done" ? ROLES.filter((r) => r !== "main" && !parts.some((p) => p.role === r)) : [];
  const byCall = new Map<string, CrewPart[]>();
  for (const part of parts) byCall.set(part.call_id, [...(byCall.get(part.call_id) ?? []), part]);
  const sent = new Set(flow.flatMap((e) => (e.kind === "round" ? e.parts : [])));
  const older = parts.filter((p) => !sent.has(p.call_id)); // still running from an earlier task
  const rounds = flow.filter((e) => e.kind === "round").length;
  const away = busy && leader.state !== "waiting" && !parts.some((p) => p.state === "running" || p.state === "waiting");
  const keyOf = (part: CrewPart) => part.id ?? part.call_id;
  const number = (part: CrewPart) => parts.indexOf(part) + 1;
  const toggle = (part: CrewPart) => setOpen(open === keyOf(part) ? "" : keyOf(part));

  const card = (part: CrewPart) => {
    const look = PART[part.state];
    const seconds = since(current && part.state === "running", part.started_at, part.elapsed_s, now);
    const model = who(part.model, part.provider_label, part.effort);
    return (
      <button
        key={keyOf(part)}
        type="button"
        aria-expanded={open === keyOf(part)}
        className={`cr-card cr-part ${part.state === "waiting" ? "dark" : ""} ${part.state === "failed" ? "bk failed" : ""} ${open === keyOf(part) ? "on" : ""}`}
        onClick={() => toggle(part)}
      >
        <Picture role={part.role} mod={look.picture} />
        <span className="cr-body">
          <span className="cr-role">
            <span className="cr-no">{number(part)}</span>
            {part.role_label}
          </span>
          {model && (
            <span className="cr-who-line mono" title={model}>
              {model}
            </span>
          )}
          <span className="cr-task" title={part.title}>{part.title}</span>
          <span className="cr-line" title={line(part)}>{line(part)}</span>
          {part.denials.length > 0 && (
            <span className="cr-line errc">
              {T("DESKTOP_CREW_DENIED")}: {[...new Set(part.denials)].join(", ")}
            </span>
          )}
          <span className="cr-foot">
            <State tone={look.tone} text={part.state_label} />
            {part.background && part.state === "running" && <span className="muted">{T("DESKTOP_CREW_BACKGROUND")}</span>}
            <span className="cr-measure">{measure(seconds, part.cost_usd)}</span>
          </span>
        </span>
      </button>
    );
  };

  const row = (part: CrewPart) => {
    const look = PART[part.state];
    const seconds = since(current && part.state === "running", part.started_at, part.elapsed_s, now);
    const model = who(part.model, part.provider_label, part.effort);
    return (
      <button
        key={keyOf(part)}
        type="button"
        aria-expanded={open === keyOf(part)}
        className={`cr-row ${part.state === "waiting" ? "dark" : ""} ${part.state === "failed" ? "bk failed" : ""}`}
        onClick={() => toggle(part)}
      >
        <Head role={part.role} size={48} mod={look.head} />
        <span className="cr-who">
          <b>
            <span className="cr-no">{number(part)}</span>
            {part.role_label}
          </b>
          <span className="mono" title={model}>{model}</span>
        </span>
        <span className="cr-what">
          <b title={part.title}>{part.title}</b>
          <span title={line(part)}>{line(part)}</span>
        </span>
        <State tone={look.tone} text={part.state_label} />
        <span className="cr-measure">{measure(seconds, part.cost_usd)}</span>
      </button>
    );
  };

  const round = (key: string, members: CrewPart[], quiet: boolean) => {
    const shown = members.find((p) => keyOf(p) === open);
    return (
      <li key={key} className={quiet ? "cr-round quiet" : "cr-round"}>
        {members.length > MAX_CARDS ? <div className="cr-rows">{members.map(row)}</div> : <div className="cr-parts">{members.map(card)}</div>}
        {shown && <Detail key={keyOf(shown)} part={shown} />}
      </li>
    );
  };

  let seen = 0;
  return (
    <div className="cr-page">
      <header className="cr-page-head">
        <h1 title={session.title}>{session.title}</h1>
        {current && session.running ? (
          <State tone={session.state === "waiting" ? "warn" : "live"} text={L("DESKTOP_TAB_STATE", session.state)} />
        ) : (
          !idle && <State tone={LEADER[leader.state].tone} text={leader.state_label} />
        )}
        {elapsed !== null && <span className="cr-head-meta">{duration(elapsed)}</span>}
        <span className="grow" />
        {latest && latest.tasks.length > 1 && (
          <select
            className="select slim cr-pick"
            aria-label={T("DESKTOP_CREW_PICK_TASK")}
            value={picked ?? latest.task}
            onChange={(e) => {
              const index = Number(e.target.value);
              setOpen("");
              setPicked(index === latest.task ? null : index);
            }}
          >
            {[...latest.tasks].reverse().map((task) => (
              <option key={task.index} value={task.index}>
                {task.label}
              </option>
            ))}
          </select>
        )}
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
            <button type="button" className="btn primary" onClick={() => app.go({ page: "settings" })}>{T("DESKTOP_CREW_TURN_ON")}</button>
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
            <article className={`cr-card leader ${leader.state === "waiting" ? "bk asks" : ""} ${leader.state === "failed" ? "bk failed" : ""}`}>
              <Picture role="main" mod={LEADER[leader.state].picture} />
              <div className="cr-body">
                <h2>
                  {L("ROLE_CREW_LABELS", "main")}
                  {leader.model && <small className="mono">{who(leader.model, leader.provider_label, leader.effort)}</small>}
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

            {parts.length > 0 && (
              <ol className="plain cr-flow" aria-label={T("DESKTOP_CREW_FLOW")}>
                {older.length > 0 && round("older", older, false)}
                {flow.map((entry, index) => {
                  if (entry.kind === "round") {
                    seen += 1;
                    const members = entry.parts.flatMap((call) => byCall.get(call) ?? []);
                    const moving = members.some((p) => p.state === "running" || p.state === "waiting");
                    return round(`round-${index}`, members, running && seen < rounds && !moving);
                  }
                  if (entry.final)
                    return entry.text ? (
                      <li key={`end-${index}`}>
                        <Conclusion text={entry.text} />
                      </li>
                    ) : null;
                  return (
                    <li key={`leader-${index}`} className="cr-said">
                      <Head role="main" size={32} />
                      <p title={entry.text || entry.line}>{entry.line}</p>
                    </li>
                  );
                })}
                {away && (
                  <li className="cr-said" role="status">
                    <Head role="main" size={32} mod="lit" />
                    <p>{T("DESKTOP_CREW_LEADER_BUSY")}</p>
                  </li>
                )}
              </ol>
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
              <b>{measure(since(busy, leader.started_at, totals.elapsed_s, now), totals.cost_usd)}</b>
              <span className="grow" />
              <span className="muted">{totals.tally}</span>
            </footer>
          </>
        )}
        <div ref={tail} />
      </div>
    </div>
  );
}
