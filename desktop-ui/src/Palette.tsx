// The command palette (Ctrl+K): one box to reach a session, a page, a view of the open session or
// an action. Sessions come from the same search the left rail uses.
import { useEffect, useMemo, useRef, useState } from "react";
import { useApp, type Route, type View } from "./ctx";
import { T } from "./texts";
import type { Sidebar } from "./types";
import { Icon, useDebounced, useResource, type IconName } from "./ui";

interface Entry {
  key: string;
  group: string;
  label: string;
  icon: IconName;
  run: () => void;
}

const PAGES: { page: Route["page"]; icon: IconName; text: string }[] = [
  { page: "projects", icon: "folder", text: "DESKTOP_NAV_PROJECTS" },
  { page: "tasks", icon: "tasks", text: "DESKTOP_NAV_TASKS" },
  { page: "memory", icon: "memory", text: "DESKTOP_NAV_MEMORY" },
  { page: "custom", icon: "sliders", text: "DESKTOP_NAV_CUSTOM" },
  { page: "settings", icon: "settings", text: "DESKTOP_NAV_SETTINGS" },
];

const VIEWS: { view: View; icon: IconName; text: string }[] = [
  { view: "work", icon: "work", text: "DESKTOP_VIEW_WORK" },
  { view: "changes", icon: "changes", text: "DESKTOP_REVIEW_TITLE" },
  { view: "terminal", icon: "terminal", text: "DESKTOP_NAV_TERMINAL" },
  { view: "files", icon: "file", text: "DESKTOP_NAV_FILES" },
  { view: "timeline", icon: "history", text: "DESKTOP_VIEW_TIMELINE" },
  { view: "inside", icon: "spark", text: "DESKTOP_VIEW_INSIDE" },
  { view: "compare", icon: "panel", text: "DESKTOP_COMPARE_TITLE" },
];

const fold = (text: string) => text.toLocaleLowerCase("tr");

export function Palette({ onClose }: { onClose: () => void }) {
  const app = useApp();
  const [query, setQuery] = useState("");
  const [at, setAt] = useState(0);
  const search = useDebounced(query);
  const { data } = useResource<Sidebar>("/api/sidebar", { q: search });
  const input = useRef<HTMLInputElement>(null);

  const entries = useMemo(() => {
    const done = (run: () => void) => () => {
      onClose();
      run();
    };
    const found: Entry[] = [
      { key: "new", group: "DESKTOP_PALETTE_ACTIONS", label: T("DESKTOP_NEW_SESSION"), icon: "plus", run: done(() => app.go({ page: "home" })) },
      { key: "connect", group: "DESKTOP_PALETTE_ACTIONS", label: T("DESKTOP_CONN_DIALOG_OPEN"), icon: "settings", run: done(app.connect) },
    ];
    if (app.front && app.sessions[app.front]) {
      const id = app.front;
      for (const v of VIEWS) found.push({ key: `view-${v.view}`, group: "DESKTOP_PALETTE_VIEWS", label: T(v.text), icon: v.icon, run: done(() => app.go({ page: "session", id, view: v.view })) });
    }
    for (const p of PAGES) found.push({ key: `page-${p.page}`, group: "DESKTOP_PALETTE_PAGES", label: T(p.text), icon: p.icon, run: done(() => app.go({ page: p.page } as Route)) });
    for (const group of data?.groups ?? [])
      for (const row of group.rows)
        found.push({
          key: `s-${row.key}`,
          group: "DESKTOP_PALETTE_SESSIONS",
          label: row.title,
          icon: "work",
          run: done(() => (row.id ? app.go({ page: "session", id: row.id, view: "work" }) : void app.openSaved(row.key))),
        });
    const q = fold(search.trim());
    return q ? found.filter((e) => e.key.startsWith("s-") || fold(e.label).includes(q)) : found;
  }, [app, data, search, onClose]);

  useEffect(() => {
    input.current?.focus();
  }, []);
  useEffect(() => {
    setAt(0);
  }, [search]);

  const onKey = (event: React.KeyboardEvent) => {
    if (event.key === "Escape") onClose();
    else if (event.key === "ArrowDown") {
      event.preventDefault();
      setAt((n) => Math.min(entries.length - 1, n + 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setAt((n) => Math.max(0, n - 1));
    } else if (event.key === "Enter") entries[at]?.run();
  };

  let last = "";
  return (
    <div className="scrim top" role="presentation" onClick={onClose}>
      <div className="dialog palette" role="dialog" aria-modal="true" aria-label={T("DESKTOP_PALETTE_TITLE")} onClick={(e) => e.stopPropagation()} onKeyDown={onKey}>
        <input ref={input} className="palette-input" value={query} onChange={(e) => setQuery(e.target.value)} placeholder={T("DESKTOP_PALETTE_PLACEHOLDER")} aria-label={T("DESKTOP_PALETTE_PLACEHOLDER")} />
        <ul className="plain palette-list" role="listbox">
          {entries.length === 0 && <li className="muted small pad">{T("DESKTOP_PALETTE_EMPTY")}</li>}
          {entries.map((entry, index) => {
            const heading = entry.group !== last ? entry.group : "";
            last = entry.group;
            return (
              <li key={entry.key} role="presentation">
                {heading && <h4 className="palette-group">{T(heading)}</h4>}
                <button type="button" role="option" aria-selected={index === at} className={`palette-item ${index === at ? "on" : ""}`} onMouseEnter={() => setAt(index)} onClick={entry.run}>
                  <Icon name={entry.icon} size={15} />
                  <span className="break">{entry.label}</span>
                </button>
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}
