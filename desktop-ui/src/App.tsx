import { useCallback, useEffect, useMemo, useState } from "react";
import { AppContext, type App as AppState, type Route } from "./ctx";
import { connect, get, listen, post, del, themeUrl, type Push } from "./api";
import { HomePage } from "./HomePage";
import { CustomPage, MemoryPage, ProjectsPage, TasksPage } from "./Pages";
import { Rail } from "./Rail";
import { SessionView } from "./SessionView";
import { SettingsView } from "./SettingsView";
import { loadTexts, T } from "./texts";
import type { Home, Session } from "./types";

export default function App() {
  const [ready, setReady] = useState(false);
  const [link, setLink] = useState(true);
  const [route, setRoute] = useState<Route>({ page: "home" });
  const [front, setFront] = useState<string>();
  const [sessions, setSessions] = useState<Record<string, Session>>({});
  const [ticks, setTicks] = useState({ sidebar: 0, home: 0, project: 0 });
  const [theme, setTheme] = useState(0);
  const [seed, setSeed] = useState<{ text: string; n: number }>();
  const [collapsed, setCollapsed] = useState(false);
  const [error, setError] = useState(false);
  const [header, setHeader] = useState({ project: "", branch: "" });

  const bump = useCallback((what: "sidebar" | "home" | "project" = "project") => setTicks((t) => ({ ...t, [what]: t[what] + 1 })), []);

  useEffect(() => {
    let stop = () => {};
    void (async () => {
      try {
        await connect();
        await loadTexts();
        setReady(true);
        stop = listen(
          (push: Push) => {
            if (push.type === "session") setSessions((all) => ({ ...all, [push.id]: push.data as Session }));
            else if (push.type === "closed")
              setSessions((all) => {
                const { [push.id]: _gone, ...rest } = all;
                return rest;
              });
            else if (push.type === "theme") setTheme((n) => n + 1);
            else bump(push.type);
          },
          (open) => {
            setLink(open);
            if (open) bump("sidebar");
          },
        );
      } catch {
        setError(true);
      }
    })();
    return () => stop();
  }, [bump]);

  // The project name and branch in the rail follow the start page's numbers.
  useEffect(() => {
    if (!ready) return;
    void get<Home>("/api/home").then((h) => setHeader({ project: h.project.name, branch: h.project.git?.branch ?? "" }));
  }, [ready, ticks.home, ticks.project]);

  const go = useCallback((next: Route) => {
    setRoute(next);
    if (next.page === "session") setFront(next.id);
  }, []);

  // A session in front that this window has not read yet (opened from another place).
  useEffect(() => {
    if (route.page !== "session" || sessions[route.id]) return;
    get<Session>(`/api/sessions/${route.id}`).then((s) => setSessions((all) => ({ ...all, [s.id]: s }))).catch(() => setRoute({ page: "home" }));
  }, [route, sessions]);

  const app: AppState = useMemo(
    () => ({
      route,
      go,
      sessions,
      front,
      ticks,
      seed,
      suggest: (text) => {
        setSeed({ text, n: Date.now() });
        setRoute({ page: "home" });
      },
      start: async (text) => {
        const { id } = await post<{ id: string }>("/api/sessions", { text });
        go({ page: "session", id, view: "work" });
      },
      openSaved: async (key) => {
        try {
          const { id } = await post<{ id: string }>("/api/sessions/open", { key });
          go({ page: "session", id, view: "work" });
        } catch {
          bump("sidebar");
        }
      },
      close: async (id) => {
        await del(`/api/sessions/${id}`);
        setSessions((all) => {
          const { [id]: _gone, ...rest } = all;
          return rest;
        });
        setRoute({ page: "home" });
      },
      bump: () => bump("project"),
    }),
    [route, go, sessions, front, ticks, seed, bump],
  );

  if (error) return <div className="boot">{T("DESKTOP_LINK_LOST")}</div>;
  if (!ready) return <div className="boot">…</div>;

  const session = route.page === "session" ? sessions[route.id] : undefined;
  return (
    <AppContext.Provider value={app}>
      <link rel="stylesheet" href={themeUrl(theme)} />
      <div className={`shell ${collapsed ? "collapsed" : ""}`}>
        <Rail project={header.project} branch={header.branch} collapsed={collapsed} onToggle={() => setCollapsed((c) => !c)} />
        <main className="main">
          {!link && <div className="banner" role="alert">{T("DESKTOP_LINK_LOST")}</div>}
          {route.page === "home" && <HomePage />}
          {route.page === "session" && session && <SessionView session={session} view={route.view} />}
          {route.page === "projects" && <ProjectsPage />}
          {route.page === "tasks" && <TasksPage />}
          {route.page === "memory" && <MemoryPage />}
          {route.page === "custom" && <CustomPage />}
          {route.page === "settings" && <SettingsView />}
        </main>
      </div>
    </AppContext.Provider>
  );
}
