// The project-wide pages: projects, tasks, memory and customization.
import { useState } from "react";
import { post } from "./api";
import { useApp } from "./ctx";
import { Markdown } from "./markdown";
import { L, T } from "./texts";
import { Badge, Button, Card, Chips, Empty, Icon, Page, useDebounced, useResource } from "./ui";
import type { Git, ProjectRow, Tasks } from "./types";

// ------------------------------------------------------------------ projects

export function ProjectsPage() {
  const app = useApp();
  const { data, reload } = useResource<{ projects: ProjectRow[]; canAdd: boolean }>("/api/projects", {}, app.ticks.project);
  const [failed, setFailed] = useState(false);

  const open = async (path: string) => {
    const reply = await post<{ ok: boolean }>("/api/projects/open", { path });
    setFailed(!reply.ok);
    if (reply.ok) {
      app.bump();
      app.go({ page: "home" });
    }
  };
  const add = async () => {
    const path = await window.openhood?.pickFolder(T("DESKTOP_PROJECT_PICK"));
    if (path) await open(path);
  };
  const remove = async (path: string) => {
    await post("/api/projects/remove", { path });
    reload();
  };

  return (
    <Page title={T("DESKTOP_PROJECTS_TITLE")} note={T("DESKTOP_PROJECTS_NOTE")} actions={data?.canAdd && <Button kind="primary" icon="plus" onClick={() => void add()}>{T("DESKTOP_PROJECT_ADD")}</Button>}>
      {failed && <p className="note err">{T("DESKTOP_PROJECT_FAILED")}</p>}
      <div className="cards">
        {data?.projects.map((p) => (
          <Card key={p.path}>
            <div className="row between">
              <strong>{p.name}</strong>
              <div className="row">
                {p.active && <Badge tone="ok">{T("DESKTOP_PROJECT_ACTIVE")}</Badge>}
                {!p.exists && <Badge tone="warn">{T("DESKTOP_PROJECT_MISSING")}</Badge>}
              </div>
            </div>
            <p className="muted small break">{p.path}</p>
            <GitLine git={p.git} />
            <p className="muted small">{p.meta}</p>
            <div className="row end">
              <Button disabled={p.inUse} title={p.inUse ? T("DESKTOP_PROJECT_REMOVE_BUSY") : T("DESKTOP_PROJECT_REMOVE_TIP")} onClick={() => void remove(p.path)}>
                {T("DESKTOP_PROJECT_REMOVE")}
              </Button>
              {p.exists && !p.active && <Button kind="primary" onClick={() => void open(p.path)}>{T("DESKTOP_PROJECT_OPEN")}</Button>}
            </div>
          </Card>
        ))}
      </div>
    </Page>
  );
}

function GitLine({ git }: { git: Git | null }) {
  return git ? (
    <p className="small">
      <Icon name="branch" size={13} /> {git.line}
    </p>
  ) : null;
}

// ------------------------------------------------------------------ tasks

export function TasksPage() {
  const app = useApp();
  const [kind, setKind] = useState("all");
  const [query, setQuery] = useState("");
  const search = useDebounced(query);
  const { data } = useResource<Tasks>("/api/tasks", { kind, q: search }, app.ticks.sidebar + app.ticks.home);
  return (
    <Page title={T("DESKTOP_TASKS_TITLE")} note={data?.summary}>
      <h2 className="section">{T("DESKTOP_TASKS_LIVE")}</h2>
      {data?.live.length === 0 && <p className="muted">{T("DESKTOP_TASKS_LIVE_NONE")}</p>}
      <ul className="plain tasks-list">
        {data?.live.map((s) => (
          <li key={s.id}>
            <button type="button" className="task" onClick={() => app.go({ page: "session", id: s.id, view: "work" })}>
              <span className={`dot ${s.state}`} aria-hidden="true" />
              <span className="task-text">
                <span>{s.title}</span>
                <span className="muted small">{s.label} · {s.project}</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
      <h2 className="section">{T("DESKTOP_TASKS_HISTORY")}</h2>
      <div className="row between wrap">
        <Chips value={kind} onPick={setKind} options={(data?.filters ?? []).map((f) => ({ value: f.kind, label: f.label }))} />
        <label className="search wide-search">
          <Icon name="search" size={15} />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={T("DESKTOP_TASKS_SEARCH")} aria-label={T("DESKTOP_TASKS_SEARCH")} />
        </label>
      </div>
      {data && data.history.length === 0 && <p className="muted">{query || kind !== "all" ? T("DESKTOP_TASKS_NO_MATCH") : T("DESKTOP_TASKS_NONE")}</p>}
      <ul className="plain tasks-list">
        {data?.history.map((t) => (
          <li key={t.key + t.text + t.meta}>
            <button type="button" className="task" onClick={() => void app.openSaved(t.key)}>
              <span className={`dot ${t.kind}`} aria-hidden="true" />
              <span className="task-text">
                <span>{t.text}</span>
                <span className="muted small">{t.meta}</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
    </Page>
  );
}

// ------------------------------------------------------------------ memory

interface Memory {
  note: string;
  status: string;
  warnings: string[];
  count: string;
  notes: { rel: string; folder: string; title: string; summary: string }[];
}

export function MemoryPage() {
  const [query, setQuery] = useState("");
  const [folder, setFolder] = useState("*");
  const [rel, setRel] = useState("");
  const search = useDebounced(query);
  const { data } = useResource<Memory>("/api/memory", { q: search });
  const { data: body } = useResource<{ text: string }>(rel ? "/api/memory/note" : null, { rel });
  const folders = [...new Set((data?.notes ?? []).map((n) => n.folder))];
  const shown = (data?.notes ?? []).filter((n) => folder === "*" || n.folder === folder);
  return (
    <Page title={T("DESKTOP_MEMORY_TITLE")} note={T("DESKTOP_MEMORY_NOTE")}>
      {data?.note ? (
        <Empty icon="memory" title={T("DESKTOP_MEMORY_TITLE")} text={data.note} />
      ) : (
        <>
          <p className="muted small">{[data?.status, ...(data?.warnings ?? [])].filter(Boolean).join(" · ")}</p>
          <div className="row between wrap">
            <Chips value={folder} onPick={setFolder} options={[{ value: "*", label: T("DESKTOP_MEMORY_ALL") }, ...folders.map((f) => ({ value: f, label: f ? L("DESKTOP_MEMORY_FOLDERS", f) : T("DESKTOP_MEMORY_TOP") }))]} />
            <label className="search wide-search">
              <Icon name="search" size={15} />
              <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={T("DESKTOP_MEMORY_SEARCH")} aria-label={T("DESKTOP_MEMORY_SEARCH")} />
            </label>
          </div>
          <p className="muted small">{data?.count}</p>
          <div className="split memory">
            <div className="list-pane">
              {shown.length === 0 && <p className="muted pad">{T("DESKTOP_MEMORY_NO_MATCH")}</p>}
              {shown.map((n) => (
                <button key={n.rel} type="button" className={`entry note-entry ${n.rel === rel ? "on" : ""}`} onClick={() => setRel(n.rel)}>
                  <strong>{n.title}</strong>
                  <span className="muted small">{n.summary}</span>
                </button>
              ))}
            </div>
            <div className="detail-pane pad">{body ? <Markdown text={body.text} /> : <Empty icon="memory" title={T("DESKTOP_MEMORY_TITLE")} text={T("DESKTOP_MEMORY_PICK")} />}</div>
          </div>
        </>
      )}
    </Page>
  );
}

// ------------------------------------------------------------------ customization

interface Custom {
  skills: { name: string; description: string; source: string }[];
  skillProblems: string;
  instructions: { kind: string; text: string }[];
  hooks: { event: string; matcher: string; command: string }[];
  hookProblems: string;
}

export function CustomPage() {
  const { data } = useResource<Custom>("/api/customizations");
  return (
    <Page title={T("DESKTOP_CUSTOM_TITLE")} note={T("DESKTOP_CUSTOM_NOTE")}>
      <div className="cards">
        <Card title={T("DESKTOP_CUSTOM_SKILLS")}>
          {data?.skills.length === 0 && <p className="muted small">{T("DESKTOP_CUSTOM_SKILLS_NONE")}</p>}
          <ul className="plain">
            {data?.skills.map((s) => (
              <li key={s.name} className="item">
                <div className="row between"><strong>{s.name}</strong><Badge>{s.source}</Badge></div>
                <span className="muted small">{s.description}</span>
              </li>
            ))}
          </ul>
          {data?.skillProblems && <p className="note err small">{data.skillProblems}</p>}
        </Card>
        <Card title={T("DESKTOP_CUSTOM_INSTRUCTIONS")}>
          {data?.instructions.length === 0 && <p className="muted small">{T("DESKTOP_CUSTOM_INSTRUCTIONS_NONE")}</p>}
          <ul className="plain">
            {data?.instructions.map((i) => (
              <li key={i.text} className="item"><strong>{i.kind}</strong><span className="muted small">{i.text}</span></li>
            ))}
          </ul>
        </Card>
        <Card title={T("DESKTOP_CUSTOM_HOOKS")}>
          {data?.hooks.length === 0 && <p className="muted small">{T("DESKTOP_CUSTOM_HOOKS_NONE")}</p>}
          <ul className="plain">
            {data?.hooks.map((h, i) => (
              <li key={i} className="item"><strong>{h.event} · {h.matcher}</strong><code className="small break">{h.command}</code></li>
            ))}
          </ul>
          {data?.hookProblems && <p className="note err small">{data.hookProblems}</p>}
        </Card>
      </div>
    </Page>
  );
}
