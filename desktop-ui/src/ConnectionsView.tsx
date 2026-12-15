// Provider sign-in: the ChatGPT browser login, API keys and local servers. A key is typed here,
// goes to the sidecar once and is never shown again: each provider is only "connected" or not.
import { useState, type ReactNode } from "react";
import { post } from "./api";
import { useApp } from "./ctx";
import { L, T } from "./texts";
import type { ConnectionItem, Connections, Outcome } from "./types";
import { Badge, Button, Card, useResource } from "./ui";

function Shell({ bare, children }: { bare?: boolean; children: ReactNode }) {
  return bare ? <div>{children}</div> : <Card title={T("DESKTOP_SETTINGS_CONNECTIONS")}>{children}</Card>;
}

export function ConnectionsView({ onChange, bare }: { onChange: () => void; bare?: boolean }) {
  const app = useApp();
  const { data, reload } = useResource<Connections>("/api/connections", {}, app.ticks.connections);
  const [editing, setEditing] = useState<string | undefined>();
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [notes, setNotes] = useState<Record<string, Outcome>>({});
  if (!data) return null;

  const run = async (name: string, url: string, body?: object) => {
    setBusy(true);
    try {
      const result = await post<Outcome>(url, body);
      if (!(url.endsWith("/login") && result.ok)) setNotes((all) => ({ ...all, [name]: result }));
      if (result.ok) {
        setEditing(undefined);
        setKey("");
      }
    } finally {
      setBusy(false);
      reload();
      onChange();
    }
  };

  const waiting = data.login.state === "waiting";
  return (
    <Shell bare={bare}>
      <p className="muted small">{T("DESKTOP_SETTINGS_CONNECTIONS_NOTE")}</p>
      <ul className="plain">
        {data.items.map((c: ConnectionItem) => {
          const note = c.kind === "login" && data.login.message && !waiting ? { ok: c.ready, text: data.login.message } : notes[c.name];
          return (
            <li key={c.name} className="item">
              <div className="row between">
                <div>
                  <strong>{c.label}</strong>
                  <div className="muted small">
                    {L("DESKTOP_CONN_KIND", c.kind)} · {L("DESKTOP_CONN_SOURCE", c.source)}
                  </div>
                </div>
                <div className="row">
                  <Badge tone={c.ready ? "ok" : ""}>{c.ready ? T("DESKTOP_CONNECTED") : T("DESKTOP_NOT_CONNECTED")}</Badge>
                  {c.kind === "login" && (
                    <Button kind={c.ready ? "ghost" : "primary"} disabled={waiting || busy} onClick={() => void run(c.name, "/api/connections/chatgpt/login")}>
                      {T("DESKTOP_CONN_LOGIN")}
                    </Button>
                  )}
                  {c.kind === "key" && editing !== c.name && (
                    <Button kind={c.ready ? "ghost" : "primary"} disabled={busy} onClick={() => { setEditing(c.name); setKey(""); }}>
                      {c.ready ? T("DESKTOP_CONN_CHANGE_KEY") : T("DESKTOP_CONN_ADD_KEY")}
                    </Button>
                  )}
                  {c.kind === "local" && (
                    <Button kind="ghost" disabled={busy} onClick={() => void run(c.name, `/api/connections/${c.name}/check`)}>
                      {T("DESKTOP_CONN_CHECK")}
                    </Button>
                  )}
                  {c.kind !== "local" && c.ready && c.source !== "env" && (
                    <Button kind="ghost" disabled={busy || waiting} onClick={() => void run(c.name, `/api/connections/${c.name}/disconnect`)}>
                      {T("DESKTOP_CONN_DISCONNECT")}
                    </Button>
                  )}
                </div>
              </div>
              {c.kind === "key" && editing === c.name && (
                <form
                  className="row key-form"
                  onSubmit={(event) => {
                    event.preventDefault();
                    void run(c.name, `/api/connections/${c.name}/key`, { key });
                  }}
                >
                  <input
                    type="password"
                    className="key-input"
                    autoFocus
                    autoComplete="off"
                    spellCheck={false}
                    value={key}
                    placeholder={T("DESKTOP_CONN_KEY_PLACEHOLDER")}
                    aria-label={T("DESKTOP_CONN_KEY_LABEL")}
                    onChange={(event) => setKey(event.target.value)}
                  />
                  <Button type="submit" kind="primary" disabled={busy || !key.trim()}>
                    {T("DESKTOP_CONN_KEY_SAVE")}
                  </Button>
                  <Button kind="ghost" onClick={() => { setEditing(undefined); setKey(""); }}>
                    {T("DESKTOP_CONN_KEY_CANCEL")}
                  </Button>
                </form>
              )}
              {c.kind === "login" && waiting && (
                <p className="note" role="status">
                  {data.login.message}
                </p>
              )}
              {c.kind === "login" && waiting && data.login.url && (
                <p className="note break">
                  {T("DESKTOP_CONN_LOGIN_URL")}: <span className="mono">{data.login.url}</span>
                </p>
              )}
              {note && <p className={note.ok ? "note" : "note err"}>{note.text}</p>}
            </li>
          );
        })}
      </ul>
    </Shell>
  );
}
