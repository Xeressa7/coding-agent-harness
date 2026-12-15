// The layer experiment: the same task twice, with two layer settings, in two throw-away copies of
// the project. The arms sit side by side: the numbers, then each arm's files, diff and answer.
// One run proves nothing, and the screen says so. Progress arrives by the sidecar's `compare` push.
import { useEffect, useState } from "react";
import { del, post } from "./api";
import { useApp } from "./ctx";
import { useConfirm } from "./Dialog";
import { DiffView } from "./DiffView";
import { T, L } from "./texts";
import type { Compare, CompareArm, DiffRow, Inside, Session } from "./types";
import { Badge, Button, Card, useResource } from "./ui";

interface Detail {
  path: string;
  rows: DiffRow[];
  cut: string;
  tooLong: boolean;
}

const TONE = { done: "ok", running: "active", waiting: "active", stopped: "warn", error: "err" } as const;
const money = (value: number | null) => (value === null ? "–" : `$${value.toFixed(4)}`);
const count = (value: number | null) => (value === null ? "–" : value.toLocaleString("tr"));

type Side = "a" | "b" | "";

/** Which arm is better on a row (lower is better), or none when they tie or a value is missing. */
function lower(a: number | null, b: number | null): Side {
  if (a === null || b === null || a === b) return "";
  return a < b ? "a" : "b";
}

function rowsOf(a: CompareArm, b: CompareArm, checked: boolean) {
  const pass = (arm: CompareArm) => (arm.check ? (arm.check.ok ? T("DESKTOP_COMPARE_CHECK_PASSED") : T("DESKTOP_COMPARE_CHECK_FAILED")) : "–");
  const checkWin: Side = a.check && b.check && a.check.ok !== b.check.ok ? (a.check.ok ? "a" : "b") : "";
  return [
    { key: "steps", a: String(a.steps), b: String(b.steps), win: lower(a.steps, b.steps) },
    { key: "tools", a: `${a.toolCalls} (${a.toolErrors})`, b: `${b.toolCalls} (${b.toolErrors})`, win: lower(a.toolCalls, b.toolCalls) },
    { key: "tokens", a: count(a.tokens), b: count(b.tokens), win: lower(a.tokens, b.tokens) },
    { key: "cost", a: money(a.cost), b: money(b.cost), win: lower(a.cost, b.cost) },
    { key: "seconds", a: String(a.seconds), b: String(b.seconds), win: lower(a.seconds, b.seconds) },
    { key: "files", a: String(a.files.length), b: String(b.files.length), win: "" as Side },
    ...(checked ? [{ key: "check", a: pass(a), b: pass(b), win: checkWin }] : []),
  ];
}

export function CompareView({ session }: { session: Session }) {
  const app = useApp();
  const [dialog, confirm] = useConfirm();
  const [id, setId] = useState("");
  const [task, setTask] = useState("");
  const [check, setCheck] = useState("");
  const [off, setOff] = useState<string[]>([]);
  const [problem, setProblem] = useState("");
  const [picked, setPicked] = useState<{ arm: string; path: string } | null>(null);
  const { data: inside } = useResource<Inside>(`/api/sessions/${session.id}/inside`);
  const { data } = useResource<Compare>(id ? `/api/compare/${id}` : null, {}, app.ticks.compare);
  const { data: detail } = useResource<Detail>(id && picked ? `/api/compare/${id}/file` : null, picked ?? {});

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
  const finished = !data.running;
  const rows = rowsOf(a, b, Boolean(data.check));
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
      <p className="compare-task break">{data.task}</p>
      <p className="muted small">{T("DESKTOP_COMPARE_ONE_RUN")}</p>
      {data.sameSetup !== null && (
        <p className="muted small setup">
          <span className={`dot-mark ${data.sameSetup ? "same" : "diff"}`} aria-hidden="true" />
          {T(data.sameSetup ? "DESKTOP_COMPARE_SETUP_SAME" : "DESKTOP_COMPARE_SETUP_DIFF")}
          {(data.layerDiff.onlyA.length > 0 || data.layerDiff.onlyB.length > 0) && (
            <>
              {" · "}
              {data.layerDiff.onlyA.length > 0 && `${T("DESKTOP_COMPARE_ONLY_A")}: ${data.layerDiff.onlyA.join(", ")}. `}
              {data.layerDiff.onlyB.length > 0 && `${T("DESKTOP_COMPARE_ONLY_B")}: ${data.layerDiff.onlyB.join(", ")}.`}
            </>
          )}
        </p>
      )}

      <table className="compare-table">
        <thead>
          <tr>
            <th />
            {data.arms.map((arm) => (
              <th key={arm.key}>
                <span>{arm.label}</span> <Badge tone={TONE[arm.state as keyof typeof TONE]}>{L("DESKTOP_COMPARE_STATES", arm.state)}</Badge>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              <th>{L("DESKTOP_COMPARE_ROWS", row.key)}</th>
              {(["a", "b"] as const).map((side) => {
                const better = finished && row.win === side;
                return (
                  <td key={side} className={better ? "win" : ""} title={better ? T("DESKTOP_COMPARE_BETTER") : undefined}>
                    {row[side]}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>

      <div className="pair">
        {data.arms.map((arm) => (
          <Card key={arm.key} title={`${arm.label} · ${T("DESKTOP_COMPARE_FILES")}`}>
            {arm.problem && <p className="note err">{arm.problem}</p>}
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
            {picked?.arm === arm.key && detail && (
              <div className="compare-diff">{detail.tooLong ? <p className="muted small">{T("DESKTOP_TIMELINE_EMPTY_TEXT")}</p> : <DiffView rows={detail.rows} cut={detail.cut} />}</div>
            )}
            {arm.check && !arm.check.ok && arm.check.output && <pre className="small">{arm.check.output}</pre>}
            {arm.answer && (
              <>
                <h4>{T("DESKTOP_COMPARE_ANSWER")}</h4>
                <p className="small">{arm.answer}</p>
              </>
            )}
          </Card>
        ))}
      </div>
    </div>
  );
}
