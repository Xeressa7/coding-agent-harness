// Settings: model, thinking level, layers, theme and connections. The choices apply to the open
// session (new sessions use them too) and are locked while a task runs. A key is never shown: a
// provider is only "connected" or not.
import { useState } from "react";
import { post } from "./api";
import { useApp } from "./ctx";
import { T, table } from "./texts";
import type { Settings } from "./types";
import { ConnectionsView } from "./ConnectionsView";
import { canNotify, notifyOn, setNotify } from "./notify";
import { Button, Card, Chips, Page, useResource } from "./ui";

export function SettingsView() {
  const app = useApp();
  const session = app.front && app.sessions[app.front] ? app.front : undefined; // the session in front
  const { data, reload } = useResource<Settings>("/api/settings", { session });
  const [category, setCategory] = useState("model");
  const [notices, setNotices] = useState(notifyOn());
  const [status, setStatus] = useState("");
  const [on, setOn] = useState<string[] | null>(null);
  if (!data) return <Page title={T("DESKTOP_SETTINGS_TITLE")}><p className="muted">{T("DESKTOP_SETTINGS_LOADING")}</p></Page>;

  const params = { session };
  const change = async (path: string, body: object) => {
    const reply = await post<{ text?: string }>(path, body, params);
    setStatus(reply.text ?? "");
    app.bump();
    reload();
  };
  const layers = on ?? data.layers.filter((l) => l.on).map((l) => l.name);
  const toggle = (name: string) => setOn(layers.includes(name) ? layers.filter((n) => n !== name) : [...layers, name]);
  const categories = Object.entries(table("DESKTOP_SETTINGS_CATEGORIES")).map(([value, label]) => ({ value, label }));
  const groups = [...new Set(data.layers.map((l) => l.group))];

  return (
    <Page title={T("DESKTOP_SETTINGS_TITLE")} note={data.busy ? T("DESKTOP_SETTINGS_BUSY") : T("DESKTOP_SETTINGS_SCOPE")}>
      <Chips value={category} onPick={setCategory} options={categories} />
      {status && <p className="note small">{status}</p>}
      {category === "model" && (
        <div className="cards">
          <Card title={T("DESKTOP_SETTINGS_MODEL")}>
            <p className="muted small">{data.model}</p>
            {data.models.length === 0 ? (
              <p className="muted small">{data.modelsNote}</p>
            ) : (
              <select className="select" disabled={data.busy} value={data.models.find((m) => m.current)?.value ?? ""} onChange={(e) => void change("/api/settings/model", { value: e.target.value })} aria-label={T("DESKTOP_SETTINGS_MODEL")}>
                {data.models.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
              </select>
            )}
          </Card>
          <Card title={T("DESKTOP_SETTINGS_EFFORT")}>
            {data.efforts.length === 0 ? (
              <p className="muted small">{data.effortsNote}</p>
            ) : (
              <Chips value={data.efforts.find((e) => e.current)?.value ?? ""} onPick={(value) => !data.busy && void change("/api/settings/effort", { value })} options={data.efforts.map((e) => ({ value: e.value, label: e.label }))} />
            )}
          </Card>
        </div>
      )}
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
      {category === "layers" && (
        <Card title={T("DESKTOP_SETTINGS_LAYERS")}>
          <p className="muted small">{T("DESKTOP_SETTINGS_LAYERS_NOTE")}</p>
          {groups.map((group) => (
            <div key={group} className="layer-group">
              <h4>{group}</h4>
              {data.layers.filter((l) => l.group === group).map((l) => (
                <label key={l.name} className="check layer">
                  <input type="checkbox" disabled={data.busy} checked={layers.includes(l.name)} onChange={() => toggle(l.name)} />
                  <span><strong>{l.title}</strong><span className="muted small"> {l.detail}</span></span>
                </label>
              ))}
            </div>
          ))}
          <div className="row end">
            <Button kind="primary" disabled={data.busy || on === null} onClick={() => void change("/api/settings/layers", { on: layers }).then(() => setOn(null))}>{T("DESKTOP_SETTINGS_APPLY")}</Button>
          </div>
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
