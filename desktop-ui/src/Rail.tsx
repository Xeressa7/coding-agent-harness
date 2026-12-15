// The left rail: where you are (project), how to start (new session), the sessions grouped by
// what they need from you, and the project-wide pages at the bottom.
import { useState } from "react";
import { post } from "./api";
import { useApp, type Route } from "./ctx";
import { T } from "./texts";
import type { Sidebar } from "./types";
import { Icon, IconButton, useDebounced, useResource, type IconName } from "./ui";

const PAGES: { page: Route["page"]; icon: IconName; text: string }[] = [
  { page: "tasks", icon: "tasks", text: "DESKTOP_NAV_TASKS" },
  { page: "memory", icon: "memory", text: "DESKTOP_NAV_MEMORY" },
  { page: "custom", icon: "sliders", text: "DESKTOP_NAV_CUSTOM" },
  { page: "settings", icon: "settings", text: "DESKTOP_NAV_SETTINGS" },
];

export function Rail({ project, branch, collapsed, onToggle }: { project: string; branch: string; collapsed: boolean; onToggle: () => void }) {
  const app = useApp();
  const [query, setQuery] = useState("");
  const search = useDebounced(query);
  const { data, reload } = useResource<Sidebar>("/api/sidebar", { q: search }, app.ticks.sidebar);
  const here = app.route.page === "session" ? app.route.id : "";

  const pick = (row: Sidebar["groups"][number]["rows"][number]) => {
    if (row.id) app.go({ page: "session", id: row.id, view: "work" });
    else void app.openSaved(row.key);
  };
  const pin = async (key: string) => {
    await post("/api/pins", { key });
    reload();
  };

  if (collapsed) {
    return (
      <nav className="rail narrow" aria-label="Openhood">
        <IconButton icon="right" title={T("DESKTOP_SIDEBAR_EXPAND")} onClick={onToggle} />
        <IconButton icon="search" title={T("DESKTOP_PALETTE_TIP")} onClick={app.palette} />
        <IconButton icon="plus" title={T("DESKTOP_NEW_SESSION")} onClick={() => app.go({ page: "home" })} active={app.route.page === "home"} />
        <IconButton icon="folder" title={T("DESKTOP_NAV_PROJECTS")} onClick={() => app.go({ page: "projects" })} active={app.route.page === "projects"} />
        <div className="grow" />
        {PAGES.map((p) => (
          <IconButton key={p.page} icon={p.icon} title={T(p.text)} onClick={() => app.go({ page: p.page } as Route)} active={app.route.page === p.page} />
        ))}
      </nav>
    );
  }

  return (
    <nav className="rail" aria-label="Openhood">
      <div className="brand">
        <span className="logo">
          <Icon name="spark" size={16} />
        </span>
        <strong>Openhood</strong>
        <span className="grow" />
        <IconButton icon="search" title={T("DESKTOP_PALETTE_TIP")} onClick={app.palette} />
        <IconButton icon="left" title={T("DESKTOP_SIDEBAR_COLLAPSE")} onClick={onToggle} />
      </div>

      <button type="button" className={`project ${app.route.page === "projects" ? "on" : ""}`} onClick={() => app.go({ page: "projects" })} title={T("DESKTOP_NAV_PROJECTS")}>
        <Icon name="folder" size={16} />
        <span className="project-text">
          <strong>{project}</strong>
          {branch && (
            <span className="muted">
              <Icon name="branch" size={12} /> {branch}
            </span>
          )}
        </span>
        <Icon name="down" size={14} />
      </button>

      <button type="button" className="btn primary wide" onClick={() => app.go({ page: "home" })}>
        <Icon name="plus" size={16} />
        {T("DESKTOP_NEW_SESSION")}
      </button>

      <label className="search">
        <Icon name="search" size={15} />
        <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={T("DESKTOP_SIDE_SEARCH")} aria-label={T("DESKTOP_SIDE_SEARCH")} />
      </label>

      <div className="sessions">
        {data?.groups.length === 0 && <p className="muted small pad">{data.searching ? T("DESKTOP_SIDE_NO_MATCH") : T("DESKTOP_RECENT_NONE")}</p>}
        {data?.groups.map((group) => (
          <div key={group.key} className="group">
            <h4>{group.label}</h4>
            {group.rows.map((row) => (
              <div key={row.key} className={`session ${row.id && row.id === here ? "on" : ""}`}>
                <button type="button" className="session-main" onClick={() => pick(row)} title={row.tip}>
                  <span className={`dot ${row.state}`} aria-hidden="true" />
                  <span className="session-title">{row.title}</span>
                  {row.changed > 0 && <span className="count">{row.changed}</span>}
                </button>
                <button type="button" className={`pin ${row.pinned ? "on" : ""}`} onClick={() => void pin(row.key)} title={row.pinned ? T("DESKTOP_UNPIN") : T("DESKTOP_PIN")} aria-label={row.pinned ? T("DESKTOP_UNPIN") : T("DESKTOP_PIN")}>
                  <Icon name="pin" size={13} />
                </button>
              </div>
            ))}
          </div>
        ))}
      </div>

      <div className="rail-pages">
        {PAGES.map((p) => (
          <button key={p.page} type="button" className={`nav ${app.route.page === p.page ? "on" : ""}`} onClick={() => app.go({ page: p.page } as Route)}>
            <Icon name={p.icon} size={16} />
            {T(p.text)}
          </button>
        ))}
      </div>
    </nav>
  );
}
