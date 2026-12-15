// The project's folder and git history, read only.
import { useState } from "react";
import { T } from "./texts";
import { Chips, Empty, Icon, useResource } from "./ui";

interface Listing {
  entries: { name: string; path: string; dir: boolean }[];
  hiddenText?: string;
}
interface Log {
  commits: { short: string; subject: string; author: string; when: string }[];
  note: string;
}

export function FilesView() {
  const [tab, setTab] = useState<"tree" | "log">("tree");
  return (
    <div className="files-view">
      <div className="subtabs">
        <Chips
          value={tab}
          onPick={setTab}
          options={[
            { value: "tree", label: T("DESKTOP_TREE_TAB_TREE") },
            { value: "log", label: T("DESKTOP_TREE_TAB_LOG") },
          ]}
        />
        <span className="muted small">{T("DESKTOP_TREE_NOTE")}</span>
      </div>
      {tab === "tree" ? <Tree /> : <GitLog />}
    </div>
  );
}

function Tree() {
  const [folder, setFolder] = useState("");
  const [file, setFile] = useState("");
  const { data } = useResource<Listing>("/api/files", { path: folder });
  const { data: preview } = useResource<{ text: string | null; note: string }>(file ? "/api/file" : null, { path: file });
  const parent = folder.includes("/") ? folder.slice(0, folder.lastIndexOf("/")) : "";
  return (
    <div className="split">
      <div className="list-pane">
        <div className="pane-head">
          <code className="break small">{folder || "/"}</code>
        </div>
        {folder && (
          <button type="button" className="entry" onClick={() => setFolder(parent)}>
            <Icon name="up" size={14} /> {T("DESKTOP_FOLDER_UP")}
          </button>
        )}
        {data?.entries.map((entry) => (
          <button key={entry.path} type="button" className={`entry ${entry.path === file ? "on" : ""}`} onClick={() => (entry.dir ? setFolder(entry.path) : setFile(entry.path))}>
            <Icon name={entry.dir ? "folder" : "file"} size={14} /> <span className="break">{entry.name}</span>
          </button>
        ))}
        {data?.hiddenText && <p className="muted small pad">{data.hiddenText}</p>}
      </div>
      <div className="detail-pane">
        {file && preview ? (
          preview.text !== null ? (
            <>
              <div className="pane-head"><strong className="break">{file}</strong></div>
              <pre className="output">{preview.text}</pre>
            </>
          ) : (
            <p className="muted pad">{preview.note}</p>
          )
        ) : (
          <Empty icon="file" title={T("DESKTOP_TREE_TITLE")} text={T("DESKTOP_TREE_PICK")} />
        )}
      </div>
    </div>
  );
}

function GitLog() {
  const { data } = useResource<Log>("/api/gitlog");
  if (!data) return null;
  if (data.note) return <Empty icon="branch" title={T("DESKTOP_TREE_TAB_LOG")} text={data.note} />;
  return (
    <ul className="plain commits">
      {data.commits.map((c) => (
        <li key={c.short}>
          <code>{c.short}</code>
          <span className="commit-subject">{c.subject}</span>
          <span className="muted small">{c.author} · {c.when}</span>
        </li>
      ))}
    </ul>
  );
}
