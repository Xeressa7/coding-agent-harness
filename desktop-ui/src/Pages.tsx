// The project-wide pages: memory and customization.
import { useState } from "react";
import { Markdown } from "./markdown";
import { L, T } from "./texts";
import { Badge, Card, Chips, Empty, Icon, Page, useDebounced, useResource } from "./ui";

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
