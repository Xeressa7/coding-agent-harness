// The layer experiment: the same task twice, with two layer settings, in two throw-away copies of
// the project. Side by side it shows what each arm did. One run proves nothing, and the note says so.
import { useEffect, useState } from "react";
import { del, post } from "./api";
import { useConfirm } from "./Dialog";
import { DiffView } from "./DiffView";
import { T, L } from "./texts";
import type { Compare, DiffRow, Inside, Session } from "./types";
import { Badge, Button, Card, useResource } from "./ui";

interface Detail {
  path: string;
  rows: DiffRow[];
  cut: string;
  tooLong: boolean;
}

const TONE = { done: "ok", running: "active", waiting: "active", stopped: "warn", error: "err" } as const;
const money = (value: number | null) => (value === null ? "–" : `$${value.toFixed(4)}`);

export function CompareView({ session }: { session: Session }) {
  const [dialog, confirm] = useConfirm();
  const [id, setId] = useState("");
  const [task, setTask] = useState("");
  const [check, setCheck] = useState("");
  const [off, setOff] = useState<string[]>([]);
  const [problem, setProblem] = useState("");
  const [picked, setPicked] = useState<{ arm: string; path: string } | null>(null);
  const [tick, setTick] = useState(0);
  const { data: inside } = useResource<Inside>(`/api/sessions/${session.id}/inside`);
  const { data } = useResource<Compare>(id ? `/api/compare/${id}` : null, {}, tick);
  const { data: detail } = useResource<Detail>(id && picked ? `/api/compare/${id}/file` : null, picked ?? {});

  useEffect(() => {
    if (!data?.running) return;
    const timer = window.setInterval(() => setTick((t) => t + 1), 1000);
    return () => window.clearInterval(timer);
  }, [data?.running]);

  // A comparison belongs to the session it was started in; its copies go when the window closes it.
  useEffect(() => {
    setId("");
    setPicked(null);
    setProblem("");
  }, [session.id]);

  if (!inside) return <div className="view-pad" />;
  const layersB = inside.layers.filter((l) => l.on && !off.includes(l.name)).map((l) => l.name);

  const start = async () => {
    if (!(await confirm({ title: T("DESKTOP_COMPARE_CONFIRM_TITLE"), text: T("DESKTOP_COMPARE_CONFIRM_TEXT"), yes: T("DESKTOP_COMPARE_CONFIRM_YES"), no: T("DESKTOP_CLOSE_NO") }))) return;
    const reply = await post<{ ok: boolean; id?: string; text?: string }>(`/api/sessions/${session.id}/compare`, { task, layers: layersB, check });
    setProblem(reply.ok ? "" : (reply.text ?? ""));
    if (reply.ok && reply.id) setId(reply.id);
  };
  const close = async () => {
    if (id) await del(`/api/compare/${id}`);
    setId("");
    setPicked(null);
  };

  if (!id || !data) {
    return (
      <div className="view-pad compare">
        {dialog}
        <h2>{T("DESKTOP_COMPARE_TITLE")}</h2>
        <p className="muted small">{T("DESKTOP_COMPARE_NOTE")}</p>
        <Card title={T("DESKTOP_COMPARE_TASK")}>
          <textarea className="key-input" rows={3} value={task} onChange={(e) => setTask(e.target.value)} aria-label={T("DESKTOP_COMPARE_TASK")} />
          <label className="field">
            <span className="muted small">{T("DESKTOP_COMPARE_CHECK")}</span>
            <input className="key-input" value={check} onChange={(e) => setCheck(e.target.value)} />
            <span className="muted small">{T("DESKTOP_COMPARE_CHECK_HINT")}</span>
          </label>
        </Card>
        <Card title={T("DESKTOP_COMPARE_LAYERS_B")}>
          {inside.layers
            .filter((l) => l.on)
            .map((layer) => (
              <label key={layer.name} className="check">
                <input type="checkbox" checked={!off.includes(layer.name)} onChange={() => setOff(off.includes(layer.name) ? off.filter((n) => n !== layer.name) : [...off, layer.name])} />
                <span>{layer.title}</span>
              </label>
            ))}
        </Card>
        {problem && <p className="note err">{problem}</p>}
        {off.length === 0 && <p className="muted small">{T("DESKTOP_COMPARE_SAME")}</p>}
        <div className="row end">
          <Button kind="primary" icon="spark" disabled={!task.trim() || off.length === 0 || inside.busy} onClick={() => void start()}>
            {T("DESKTOP_COMPARE_START")}
          </Button>
        </div>
      </div>
    );
  }

  const [a, b] = data.arms;
  const rows: { key: string; a: string; b: string }[] = [
    { key: "steps", a: String(a.steps), b: String(b.steps) },
    { key: "tools", a: `${a.toolCalls} (${a.toolErrors})`, b: `${b.toolCalls} (${b.toolErrors})` },
    { key: "tokens", a: a.tokens === null ? "–" : a.tokens.toLocaleString("tr"), b: b.tokens === null ? "–" : b.tokens.toLocaleString("tr") },
    { key: "cost", a: money(a.cost), b: money(b.cost) },
    { key: "seconds", a: String(a.seconds), b: String(b.seconds) },
    { key: "files", a: String(a.files.length), b: String(b.files.length) },
    ...(data.check ? [{ key: "check", a: a.check ? (a.check.ok ? T("DESKTOP_COMPARE_CHECK_PASSED") : T("DESKTOP_COMPARE_CHECK_FAILED")) : "–", b: b.check ? (b.check.ok ? T("DESKTOP_COMPARE_CHECK_PASSED") : T("DESKTOP_COMPARE_CHECK_FAILED")) : "–" }] : []),
  ];
  return (
    <div className="view-pad compare">
      {dialog}
      <div className="row between">
        <h2>{T("DESKTOP_COMPARE_TITLE")}</h2>
        <div className="row">
          {data.running && <Button onClick={() => void post(`/api/compare/${id}/stop`)}>{T("DESKTOP_COMPARE_STOP")}</Button>}
          <Button kind="ghost" onClick={() => void close()}>
            {T("DESKTOP_COMPARE_CLOSE")}
          </Button>
        </div>
      </div>
      <p className="muted small">{data.task}</p>
      <p className="muted small">{T("DESKTOP_COMPARE_NOTE")}</p>

      <div className="pair">
        {data.arms.map((arm) => (
          <Card key={arm.key} title={arm.label}>
            <Badge tone={TONE[arm.state as keyof typeof TONE]}>{L("DESKTOP_COMPARE_STATES", arm.state)}</Badge>
            {arm.problem && <p className="note err">{arm.problem}</p>}
          </Card>
        ))}
      </div>
      {(data.layerDiff.onlyA.length > 0 || data.layerDiff.onlyB.length > 0) && (
        <p className="muted small">
          {data.layerDiff.onlyA.length > 0 && `${T("DESKTOP_COMPARE_ONLY_A")}: ${data.layerDiff.onlyA.join(", ")}. `}
          {data.layerDiff.onlyB.length > 0 && `${T("DESKTOP_COMPARE_ONLY_B")}: ${data.layerDiff.onlyB.join(", ")}.`}
        </p>
      )}

      <table className="compare-table">
        <thead>
          <tr>
            <th />
            <th>{a.label}</th>
            <th>{b.label}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              <th>{L("DESKTOP_COMPARE_ROWS", row.key)}</th>
              <td>{row.a}</td>
              <td>{row.b}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <div className="pair">
        {data.arms.map((arm) => (
          <Card key={arm.key} title={T("DESKTOP_COMPARE_FILES")}>
            {arm.files.length === 0 ? (
              <p className="muted small">{T("DESKTOP_TIMELINE_NO_FILES")}</p>
            ) : (
              <ul className="plain files">
                {arm.files.map((file) => (
                  <li key={file.path}>
                    <button type="button" className={`file ${picked?.arm === arm.key && picked.path === file.path ? "on" : ""}`} onClick={() => setPicked({ arm: arm.key, path: file.path })}>
                      <span className={`status ${file.code}`}>{file.status}</span>
                      <span className="file-path break">{file.path}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {arm.answer && (
              <>
                <h4>{T("DESKTOP_COMPARE_ANSWER")}</h4>
                <p className="small">{arm.answer}</p>
              </>
            )}
            {arm.check && !arm.check.ok && arm.check.output && <pre className="small">{arm.check.output}</pre>}
          </Card>
        ))}
      </div>
      {picked && detail && (
        <Card title={`${picked.arm.toUpperCase()} · ${detail.path}`}>
          {detail.tooLong ? <p className="muted small">{T("DESKTOP_TIMELINE_EMPTY_TEXT")}</p> : <DiffView rows={detail.rows} cut={detail.cut} />}
        </Card>
      )}
    </div>
  );
}
