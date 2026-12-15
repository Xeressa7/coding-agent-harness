// One session: its header (title, project, model, usage, state), the views it has (work, changes,
// terminal, files) and the one in front.
import { ChangesView } from "./ChangesView";
import { CompareView } from "./CompareView";
import { useState } from "react";
import { useApp, type View } from "./ctx";
import { useConfirm } from "./Dialog";
import { FilesView } from "./FilesView";
import { InsideView } from "./InsideView";
import { Meter } from "./Meter";
import { TimelineView } from "./TimelineView";
import { TerminalView } from "./TerminalView";
import { T, L } from "./texts";
import type { Session } from "./types";
import { Badge, Icon, IconButton, type IconName } from "./ui";
import { WorkView } from "./WorkView";

const VIEWS: { view: View; icon: IconName; text: string }[] = [
  { view: "work", icon: "work", text: "DESKTOP_VIEW_WORK" },
  { view: "changes", icon: "changes", text: "DESKTOP_REVIEW_TITLE" },
  { view: "terminal", icon: "terminal", text: "DESKTOP_NAV_TERMINAL" },
  { view: "files", icon: "file", text: "DESKTOP_NAV_FILES" },
  { view: "timeline", icon: "history", text: "DESKTOP_VIEW_TIMELINE" },
  { view: "inside", icon: "spark", text: "DESKTOP_VIEW_INSIDE" },
  { view: "compare", icon: "panel", text: "DESKTOP_COMPARE_TITLE" },
];

const SIDE_KEY = "openhood.side";

export function SessionView({ session, view }: { session: Session; view: View }) {
  const app = useApp();
  // A second view beside the one in front (chat next to files, the timeline next to the diff).
  const [side, setSide] = useState<View | "">(() => (localStorage.getItem(SIDE_KEY) as View | null) ?? "");
  const choose = (next: View | "") => {
    localStorage.setItem(SIDE_KEY, next);
    setSide(next);
  };
  const second = side && side !== view ? side : "";
  const pane = (which: View) => (
    <>
      {which === "work" && <WorkView session={session} />}
      {which === "changes" && <ChangesView session={session} />}
      {which === "terminal" && <TerminalView session={session} />}
      {which === "files" && <FilesView />}
      {which === "inside" && <InsideView session={session} />}
      {which === "timeline" && <TimelineView session={session} />}
      {which === "compare" && <CompareView session={session} />}
    </>
  );
  const [dialog, confirm] = useConfirm();
  const tone = session.state === "waiting" ? "warn" : session.state === "running" ? "active" : "";

  const close = async () => {
    if (session.running && !(await confirm({ title: T("DESKTOP_CLOSE_TITLE"), text: T("DESKTOP_CLOSE_RUNNING"), yes: T("DESKTOP_CLOSE_YES"), no: T("DESKTOP_CLOSE_NO") }))) return;
    await app.close(session.id);
  };

  return (
    <div className="session-view">
      {dialog}
      <header className="session-head">
        <div className="session-name">
          <h1 title={session.title}>{session.title}</h1>
          <span className="muted small">
            {session.project}
            {session.git?.branch && (
              <>
                {" "}
                <Icon name="branch" size={12} /> {session.git.branch}
              </>
            )}
          </span>
        </div>
        <div className="row">
          <button type="button" className="chip" onClick={() => app.go({ page: "settings" })} title={`${session.label} · ${T("DESKTOP_MODEL_TIP")}`}>
            {session.label}
          </button>
          <Meter session={session} />
          <Badge tone={tone}>{L("DESKTOP_TAB_STATE", session.state)}</Badge>
          <IconButton icon="close" title={T("DESKTOP_CLOSE_TITLE")} onClick={() => void close()} />
        </div>
      </header>
      <div className="tabs" role="tablist">
        {VIEWS.map((v) => (
          <button key={v.view} type="button" role="tab" aria-selected={view === v.view} className={`tab ${view === v.view ? "on" : ""}`} onClick={() => app.go({ page: "session", id: session.id, view: v.view })}>
            <Icon name={v.icon} size={15} />
            {T(v.text)}
            {v.view === "changes" && session.changes > 0 && <span className="count">{session.changes}</span>}
          </button>
        ))}
        <span className="grow" />
        <div className="row split-pick">
          {side && (
            <select className="select slim" value={side} onChange={(e) => choose(e.target.value as View)} aria-label={T("DESKTOP_SPLIT_PICK")}>
              {VIEWS.filter((v) => v.view !== view).map((v) => (
                <option key={v.view} value={v.view}>{T(v.text)}</option>
              ))}
            </select>
          )}
          <IconButton icon="panel" title={side ? T("DESKTOP_SPLIT_CLOSE") : T("DESKTOP_SPLIT_OPEN")} active={Boolean(side)} onClick={() => choose(side ? "" : view === "work" ? "files" : "work")} />
        </div>
      </div>
      <div className={`session-body ${second ? "two" : ""}`}>
        <div className="pane">{pane(view)}</div>
        {second && <div className="pane side-pane">{pane(second)}</div>}
      </div>
    </div>
  );
}

