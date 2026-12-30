// The left side: where you are (the working folder), how to start (new task), the tasks grouped by
// what they need from you, and the settings at the bottom.
import { post } from "./api";
import { useApp } from "./ctx";
import { T } from "./texts";
import type { Sidebar } from "./types";
import { Icon, useResource } from "./ui";

export function Rail({ project, path, branch }: { project: string; path: string; branch: string }) {
  const app = useApp();
  const { data, reload } = useResource<Sidebar>("/api/sidebar", { q: "" }, app.ticks.sidebar);
  const here = app.route.page === "session" ? app.route.id : "";
  const page = app.route.page;
  // "New task" is not a page of its own: it opens the tasks screen with the writing box ready.
  const onTasks = page === "home" || page === "tasks";

  const pick = (row: Sidebar["groups"][number]["rows"][number]) => {
    if (row.id) app.go({ page: "session", id: row.id, view: "work" });
    else void app.openSaved(row.key);
  };
  const pin = async (key: string) => {
    await post("/api/pins", { key });
    reload();
  };

  return (
    <nav className="side" aria-label="Openhood">
      <button type="button" className="plate" onClick={() => app.go({ page: "tasks" })} title={T("DESKTOP_PLATE_TIP")}>
        <span className="cap">{T("DESKTOP_PLATE_CAP")}</span>
        <b>{project}</b>
        <span className="path" title={path}>
          {path}
        </span>
        {branch && (
          <span className="path branch">
            <Icon name="branch" size={11} /> {branch}
          </span>
        )}
        <span className="swap" aria-hidden="true">
          <Icon name="swap" size={14} />
        </span>
      </button>

      <button type="button" className="srow" onClick={() => app.go({ page: "home" })}>
        <Icon name="plus" size={16} />
        {T("DESKTOP_NEW_SESSION")}
      </button>
      <button type="button" className={`srow ${onTasks ? "on" : ""}`} aria-current={onTasks ? "page" : undefined} onClick={() => app.go({ page: "tasks" })}>
        <Icon name="tasks" size={16} />
        {T("DESKTOP_NAV_TASKS")}
      </button>
      <button type="button" className={`srow ${page === "layers" ? "on" : ""}`} aria-current={page === "layers" ? "page" : undefined} onClick={() => app.go({ page: "layers" })}>
        <Icon name="layers" size={16} />
        {T("DESKTOP_NAV_LAYERS")}
      </button>

      <div className="side-list">
        {data?.groups.length === 0 && <p className="muted small pad">{T("DESKTOP_RECENT_NONE")}</p>}
        {data?.groups.map((group) => (
          <div key={group.key}>
            <h4 className="cap rule">{group.label}</h4>
            {group.rows.map((row) => (
              <div key={row.key} className={`srow-wrap ${row.id && row.id === here ? "on" : ""}`}>
                <button type="button" className="srow" aria-current={row.id && row.id === here ? "true" : undefined} onClick={() => pick(row)} title={row.tip}>
                  <span className="st" aria-hidden="true">
                    {row.state === "waiting" ? <Icon name="q" size={13} /> : <span className={`lamp ${row.state === "running" ? "live" : "off"}`} />}
                  </span>
                  <span className="t">{row.title}</span>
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

      <button type="button" className={`srow ${page === "settings" ? "on" : ""}`} onClick={() => app.go({ page: "settings" })} title={T("DESKTOP_SETTINGS_TIP")}>
        <Icon name="set" size={16} />
        {T("DESKTOP_NAV_SETTINGS")}
      </button>
    </nav>
  );
}
