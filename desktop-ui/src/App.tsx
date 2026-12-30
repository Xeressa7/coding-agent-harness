import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AppContext, type App as AppState, type Route } from "./ctx";
import { connect, get, listen, post, del, themeUrl, type Push } from "./api";
import { ConnectDialog } from "./ConnectDialog";
import { toggleMode } from "./mode";
import { notifyChange } from "./notify";
import { Palette } from "./Palette";
import { CustomPage, MemoryPage } from "./Pages";
import { Rail } from "./Rail";
import { SessionView } from "./SessionView";
import { SettingsView } from "./SettingsView";
import { TasksView } from "./TasksView";
import { LayersView } from "./LayersView";
import { TitleBar } from "./TitleBar";
import { loadTexts, T } from "./texts";
import type { Connections, CrewView, Home, Session } from "./types";
import { CrewDefs } from "./CrewArt";
import "./crew.css";

const SEEN = "openhood.connect.seen";

// The theme sheet declares `color-scheme`; the brand sheet mixes its bay colour differently for a light theme.
function markMode() {
  const style = getComputedStyle(document.documentElement);
  document.documentElement.dataset.mode = style.colorScheme.startsWith("light") ? "light" : "dark";
  // The window controls the shell draws over the title bar take the theme's own colours. The sheet
  // mixes colours, and a mixed one computes to a `color(srgb ...)` value, which the shell cannot read.
  // So each one is turned into plain hex here.
  const probe = document.createElement("span");
  probe.style.color = "var(--text)";
  probe.style.backgroundColor = "var(--bay)";
  document.body.appendChild(probe);
  const computed = getComputedStyle(probe);
  const hex = (value: string) => {
    const mixed = /^color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)/.exec(value);
    if (!mixed) return value; // already in the plain form the shell reads
    const part = (n: string) => Math.round(Math.min(1, Number(n)) * 255).toString(16).padStart(2, "0");
    return "\u0023" + part(mixed[1]!) + part(mixed[2]!) + part(mixed[3]!);
  };
  void window.openhood?.titleBar?.({ color: hex(computed.backgroundColor), symbolColor: hex(computed.color) });
  probe.remove();
}

export default function App() {
  const [ready, setReady] = useState(false);
  const [link, setLink] = useState(true);
  const [route, setRoute] = useState<Route>({ page: "home" });
  const [front, setFront] = useState<string>();
  const [sessions, setSessions] = useState<Record<string, Session>>({});
  const [connecting, setConnecting] = useState(false);
  const [palette, setPalette] = useState(false);
  const seen = useRef<Record<string, Session>>({});
  const open = useRef<(id: string) => void>(() => {});
  const [ticks, setTicks] = useState({ sidebar: 0, home: 0, project: 0, connections: 0, compare: 0, crew_setup: 0 });
  const [crews, setCrews] = useState<Record<string, CrewView>>({});
  const [theme, setTheme] = useState(0);
  const [seed, setSeed] = useState<{ text: string; n: number }>();
  const [error, setError] = useState(false);
  const [header, setHeader] = useState({ project: "", path: "", branch: "" });

  const bump = useCallback((what: "sidebar" | "home" | "project" | "connections" | "compare" | "crew_setup" = "project") => setTicks((t) => ({ ...t, [what]: t[what] + 1 })), []);

  useEffect(() => {
    let stop = () => {};
    void (async () => {
      try {
        await connect();
        await loadTexts();
        setReady(true);
        stop = listen(
          (push: Push) => {
            if (push.type === "session") {
              const next = push.data as Session;
              notifyChange(seen.current[push.id], next, (id) => open.current(id));
              seen.current[push.id] = next;
              setSessions((all) => ({ ...all, [push.id]: next }));
            }
            else if (push.type === "closed")
              setSessions((all) => {
                const { [push.id]: _gone, ...rest } = all;
                return rest;
              });
            else if (push.type === "theme") setTheme((n) => n + 1);
            else if (push.type === "crew") setCrews((all) => ({ ...all, [push.id]: push.data as CrewView }));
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

  // First look: with no cloud provider connected the sign-in window opens once (until closed).
  useEffect(() => {
    if (!ready || localStorage.getItem(SEEN) === "1") return;
    void get<Connections>("/api/connections").then((c) => {
      if (!c.items.some((i) => i.kind !== "local" && i.ready)) setConnecting(true);
    });
  }, [ready]);

  // The project name and branch in the rail follow the start page's numbers.
  useEffect(() => {
    if (!ready) return;
    void get<Home>("/api/home").then((h) => setHeader({ project: h.project.name, path: h.project.path, branch: h.project.git?.branch ?? "" }));
  }, [ready, ticks.home, ticks.project]);

  const go = useCallback((next: Route) => {
    setRoute(next);
    setSeed(undefined); // a suggestion is for the page it opened, not for every later visit
    if (next.page === "session") setFront(next.id);
  }, []);
  open.current = (id) => go({ page: "session", id, view: "work" });

  // Ctrl+P (Cmd+P on a Mac) opens the command palette from anywhere, Ctrl+, the settings. Ctrl+K
  // switches Sade and Kaput, only where the title bar shows that switch: elsewhere the change
  // would go unseen.
  const working = route.page === "session" && route.view === "work";
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
      const key = event.key.toLowerCase();
      if (key !== "p" && key !== "k" && key !== ",") return;
      event.preventDefault();
      if (event.repeat) return; // a held key acts once
      if (key === "p") setPalette((on) => !on);
      else if (key === ",") {
        setPalette(false);
        go({ page: "settings" });
      } else if (working) toggleMode();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
    };
  }, [working, go]);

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
      crews,
      // A pushed view is newer than an answer that was still on its way.
      crewLoaded: (id, view) => setCrews((all) => (all[id] ? all : { ...all, [id]: view })),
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
      connect: () => setConnecting(true),
      palette: () => setPalette(true),
    }),
    [route, go, sessions, front, ticks, crews, seed, bump],
  );

  if (error) return <div className="boot">{T("DESKTOP_LINK_LOST")}</div>;
  if (!ready) return <div className="boot">…</div>;

  const session = route.page === "session" ? sessions[route.id] : undefined;
  return (
    <AppContext.Provider value={app}>
      <link rel="stylesheet" href={themeUrl(theme)} onLoad={markMode} />
      <CrewDefs />
      <div className="shell">
        <TitleBar />
        <Rail project={header.project} path={header.path} branch={header.branch} />
        <main className="main">
          {!link && <div className="banner" role="alert">{T("DESKTOP_LINK_LOST")}</div>}
          {(route.page === "home" || route.page === "tasks") && <TasksView writing={route.page === "home" ? route : undefined} />}
          {route.page === "session" && session && <SessionView session={session} view={route.view} />}
          {route.page === "layers" && <LayersView />}
          {route.page === "memory" && <MemoryPage />}
          {route.page === "custom" && <CustomPage />}
          {route.page === "settings" && <SettingsView />}
        </main>
        {palette && <Palette onClose={() => setPalette(false)} />}
        {connecting && (
          <ConnectDialog
            onClose={() => {
              localStorage.setItem(SEEN, "1");
              setConnecting(false);
              bump("home");
            }}
          />
        )}
      </div>
    </AppContext.Provider>
  );
}
