// One session: its header (title, project, model, usage, state), the views it has (work, changes,
// terminal, files) and the one in front.
import { ChangesView } from "./ChangesView";
import { useApp, type View } from "./ctx";
import { useConfirm } from "./Dialog";
import { FilesView } from "./FilesView";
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
];

export function SessionView({ session, view }: { session: Session; view: View }) {
  const app = useApp();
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
          <button type="button" className="chip" onClick={() => app.go({ page: "settings" })} title={T("DESKTOP_MODEL_TIP")}>
            {session.label}
          </button>
          {session.tokens && (
            <span className="chip static" title={T("DESKTOP_USAGE_TITLE")}>
              {session.tokens}
              {session.cost && ` · ${session.cost}`}
            </span>
          )}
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
      </div>
      <div className="session-body">
        {view === "work" && <WorkView session={session} />}
        {view === "changes" && <ChangesView session={session} />}
        {view === "terminal" && <TerminalView session={session} />}
        {view === "files" && <FilesView />}
      </div>
    </div>
  );
}

