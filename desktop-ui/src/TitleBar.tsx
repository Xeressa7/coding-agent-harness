// The title bar: the brand, the task's name and its two tabs. In the Electron window it replaces the
// system bar (the window controls are drawn over its right end), so the empty part drags the window.
import { useApp } from "./ctx";
import { setMode, useMode } from "./mode";
import { setSide, useSide } from "./side";
import { T } from "./texts";
import { IconButton, Mark } from "./ui";
import { VIEWS } from "./views";

const TABS = [
  { view: "work", text: "DESKTOP_VIEW_WORK" },
  { view: "crew", text: "DESKTOP_VIEW_CREW" },
  { view: "changes", text: "DESKTOP_TAB_REVIEW" },
] as const;

export function TitleBar() {
  const app = useApp();
  const side = useSide();
  const mode = useMode();
  const route = app.route;
  const session = route.page === "session" ? app.sessions[route.id] : undefined;
  const view = route.page === "session" ? route.view : undefined;
  const other = view && !TABS.some((t) => t.view === view) ? VIEWS.find((v) => v.view === view) : undefined;

  return (
    <header className="titlebar">
      <div className="titlebar-in">
        <span className="brand-mark">
          <Mark />
          openhood
        </span>
        {session && route.page === "session" && (
          <>
            <span className="crumb" title={session.title}>
              {session.title}
              {other && <span className="muted"> · {T(other.text)}</span>}
            </span>
            <div className="tb-tabs" role="tablist" aria-label={T("DESKTOP_TASK_VIEW")}>
              {TABS.map((tab) => (
                <button
                  key={tab.view}
                  type="button"
                  role="tab"
                  aria-selected={view === tab.view}
                  onClick={() => app.go({ page: "session", id: route.id, view: tab.view })}
                >
                  {T(tab.text)}
                  {tab.view === "changes" && session.changes > 0 && <span className="count">{session.changes}</span>}
                </button>
              ))}
            </div>
          </>
        )}
        <span className="grow" />
        {session && view === "work" && (
          <div className="modesw" role="group" aria-label={T("DESKTOP_MODE_GROUP")} title={T("DESKTOP_MODE_TIP")}>
            <button type="button" aria-pressed={mode === "sade"} onClick={() => setMode("sade")}>
              {T("DESKTOP_TERM_MODE_SADE")}
            </button>
            <button type="button" className="switch" role="switch" aria-checked={mode === "hood"} aria-label={T("DESKTOP_TERM_MODE_HOOD")} onClick={() => setMode(mode === "hood" ? "sade" : "hood")} />
            <button type="button" aria-pressed={mode === "hood"} onClick={() => setMode("hood")}>
              {T("DESKTOP_TERM_MODE_HOOD")}
            </button>
          </div>
        )}
        {session && (
          <div className="row split-pick">
            {side && (
              <select
                className="select slim"
                value={side}
                onChange={(e) => setSide(e.target.value as typeof side)}
                aria-label={T("DESKTOP_SPLIT_PICK")}
              >
                {VIEWS.filter((v) => v.view !== view).map((v) => (
                  <option key={v.view} value={v.view}>
                    {T(v.text)}
                  </option>
                ))}
              </select>
            )}
            <IconButton
              icon="panel"
              title={side ? T("DESKTOP_SPLIT_CLOSE") : T("DESKTOP_SPLIT_OPEN")}
              active={Boolean(side)}
              onClick={() => setSide(side ? "" : view === "work" ? "files" : "work")}
            />
          </div>
        )}
      </div>
    </header>
  );
}
