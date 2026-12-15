// Provider sign-in as a grid of cards: the ChatGPT browser login, API keys and local servers. A key
// is typed here, goes to the sidecar once and is never shown again: each provider is only
// "connected" or not. Each card has one button: Connect, Manage or Check.
import { useState, type ReactNode } from "react";
import { post } from "./api";
import { useApp } from "./ctx";
import { Logo } from "./Logo";
import { L, T } from "./texts";
import type { ConnectionItem, Connections, Outcome } from "./types";
import { Badge, Button, Card, useResource } from "./ui";

const GROUPS = ["login", "key", "local"] as const;

function Shell({ bare, children }: { bare?: boolean; children: ReactNode }) {
  return bare ? <div>{children}</div> : <Card title={T("DESKTOP_SETTINGS_CONNECTIONS")}>{children}</Card>;
}

export function ConnectionsView({ onChange, bare }: { onChange: () => void; bare?: boolean }) {
  const app = useApp();
  const { data, reload } = useResource<Connections>("/api/connections", {}, app.ticks.connections);
  const [open, setOpen] = useState<{ name: string; mode: "key" | "manage" } | undefined>();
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
        setOpen(undefined);
        setKey("");
      }
    } finally {
      setBusy(false);
      reload();
      onChange();
    }
  };

  const waiting = data.login.state === "waiting";
  const login = (c: ConnectionItem) => void run(c.name, "/api/connections/chatgpt/login");
  const press = (c: ConnectionItem) => {
    if (c.kind === "local") void run(c.name, `/api/connections/${c.name}/check`);
    else if (c.ready) setOpen(open?.name === c.name && open.mode === "manage" ? undefined : { name: c.name, mode: "manage" });
    else if (c.kind === "login") login(c);
    else {
      setOpen({ name: c.name, mode: "key" });
      setKey("");
    }
  };
  const label = (c: ConnectionItem) => (c.kind === "local" ? T("DESKTOP_CONN_CHECK") : c.ready ? T("DESKTOP_CONN_MANAGE") : T("DESKTOP_CONN_CONNECT"));

  return (
    <Shell bare={bare}>
      <p className="muted small">{T("DESKTOP_SETTINGS_CONNECTIONS_NOTE")}</p>
      {GROUPS.map((group) => {
        const items = data.items.filter((c) => c.kind === group);
        if (items.length === 0) return null;
        return (
          <section key={group} className="conn-group">
            <h4>{L("DESKTOP_CONN_GROUPS", group)}</h4>
            <div className="conn-grid">
              {items.map((c: ConnectionItem) => {
                const mine = open?.name === c.name ? open.mode : undefined;
                const note = c.kind === "login" && data.login.message && !waiting ? { ok: c.ready, text: data.login.message } : notes[c.name];
                return (
                  <div key={c.name} className={`conn-card ${c.ready ? "on" : ""}`}>
                    <div className="conn-head">
                      <Logo name={c.name} title={c.title} />
                      <div className="conn-title">
                        <strong>{c.title}</strong>
                        <Badge tone={c.ready ? "ok" : ""}>{c.ready ? T("DESKTOP_CONNECTED") : T("DESKTOP_NOT_CONNECTED")}</Badge>
                      </div>
                    </div>
                    <p className="muted small conn-blurb">{c.blurb}</p>
                    {c.source && <p className="muted small">{L("DESKTOP_CONN_SOURCE", c.source)}</p>}
                    <div className="row end">
                      <Button kind={c.ready ? "ghost" : "primary"} disabled={busy || (c.kind === "login" && waiting)} onClick={() => press(c)}>
                        {label(c)}
                      </Button>
                    </div>
                    {mine === "manage" && (
                      <div className="row conn-manage">
                        {c.kind === "login" ? (
                          <Button kind="ghost" disabled={busy || waiting} onClick={() => login(c)}>
                            {T("DESKTOP_CONN_LOGIN")}
                          </Button>
                        ) : (
                          <Button kind="ghost" disabled={busy} onClick={() => { setOpen({ name: c.name, mode: "key" }); setKey(""); }}>
                            {T("DESKTOP_CONN_CHANGE_KEY")}
                          </Button>
                        )}
                        {c.source !== "env" && (
                          <Button kind="ghost" disabled={busy || waiting} onClick={() => void run(c.name, `/api/connections/${c.name}/disconnect`)}>
                            {T("DESKTOP_CONN_DISCONNECT")}
                          </Button>
                        )}
                      </div>
                    )}
                    {mine === "key" && (
                      <form
                        className="conn-key"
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
                        <div className="row end">
                          <Button kind="ghost" onClick={() => { setOpen(undefined); setKey(""); }}>
                            {T("DESKTOP_CONN_KEY_CANCEL")}
                          </Button>
                          <Button type="submit" kind="primary" disabled={busy || !key.trim()}>
                            {T("DESKTOP_CONN_KEY_SAVE")}
                          </Button>
                        </div>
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
                  </div>
                );
              })}
            </div>
          </section>
        );
      })}
    </Shell>
  );
}
