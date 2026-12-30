// Settings: the crew (who does which job), theme and connections. The choices apply to the open
// session (new sessions use them too) and are locked while a task runs. A key is never shown: a
// provider is only "connected" or not.
import { useState } from "react";
import { post } from "./api";
import { useApp } from "./ctx";
import { T, table } from "./texts";
import type { Settings } from "./types";
import { ConnectionsView } from "./ConnectionsView";
import { CrewSetupView } from "./CrewSetup";
import { canNotify, notifyOn, setNotify } from "./notify";
import { Card, Chips, Page, useResource } from "./ui";

export function SettingsView() {
  const app = useApp();
  const session = app.front && app.sessions[app.front] ? app.front : undefined; // the session in front
  const { data, reload } = useResource<Settings>("/api/settings", { session });
  const [category, setCategory] = useState("crew");
  const [notices, setNotices] = useState(notifyOn());
  const [status, setStatus] = useState("");
  if (!data) return <Page title={T("DESKTOP_SETTINGS_TITLE")}><p className="muted">{T("DESKTOP_SETTINGS_LOADING")}</p></Page>;

  const params = { session };
  const change = async (path: string, body: object) => {
    const reply = await post<{ text?: string }>(path, body, params);
    setStatus(reply.text ?? "");
    app.bump();
    reload();
  };
  const categories = Object.entries(table("DESKTOP_SETTINGS_CATEGORIES")).map(([value, label]) => ({ value, label }));

  return (
    <Page title={T("DESKTOP_SETTINGS_TITLE")} note={data.busy ? T("DESKTOP_SETTINGS_BUSY") : category === "crew" ? undefined : T("DESKTOP_SETTINGS_SCOPE")}>
      <Chips value={category} onPick={setCategory} options={categories} />
      {status && <p className="note small">{status}</p>}
      {category === "crew" && <CrewSetupView session={session} />}
      {category === "look" && canNotify() && (
        <Card title={T("DESKTOP_NOTIFY_TITLE")}>
          <p className="muted small">{T("DESKTOP_NOTIFY_NOTE")}</p>
          <label className="row">
            <input type="checkbox" checked={notices} onChange={(e) => { setNotify(e.target.checked); setNotices(e.target.checked); }} />
            {T("DESKTOP_NOTIFY_ON")}
          </label>
        </Card>
      )}
      {category === "look" && (
        <Card title={T("DESKTOP_SETTINGS_THEME")}>
          <p className="muted small">{T("DESKTOP_SETTINGS_THEME_NOTE")}</p>
          <Chips value={data.themes.find((t) => t.current)?.value ?? ""} onPick={(value) => void change("/api/settings/theme", { value })} options={data.themes.map((t) => ({ value: t.value, label: t.label }))} />
        </Card>
      )}
      {category === "permission" && (
        <Card title={T("DESKTOP_SETTINGS_PERMISSION")}>
          <p>{T("DESKTOP_SETTINGS_PERMISSION_TEXT")}</p>
        </Card>
      )}
      {category === "connections" && <ConnectionsView onChange={reload} />}
    </Page>
  );
}
