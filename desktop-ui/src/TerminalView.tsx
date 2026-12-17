// The session's terminal: what the agent ran, its background jobs, and the person's own commands.
// The person's commands run apart from the agent (the model never sees them), never while a task
// runs, and the server hides keys from their output.
import { useEffect, useState } from "react";
import { del, post } from "./api";
import { L, T } from "./texts";
import type { Session, Terminal } from "./types";
import { Badge, Button, Empty, useResource } from "./ui";

type Pick = { scope: "agent" | "job" | "yours"; id: string };

export function TerminalView({ session }: { session: Session }) {
  const [beat, setBeat] = useState(0);
  const { data, reload } = useResource<Terminal>(`/api/sessions/${session.id}/terminal`, {}, beat);
  const [pick, setPick] = useState<Pick | null>(null);
  const [line, setLine] = useState("");
  const [background, setBackground] = useState(false);

  useEffect(() => {
    const timer = window.setInterval(() => setBeat((n) => n + 1), 1000); // a running job keeps printing
    return () => window.clearInterval(timer);
  }, []);
  useEffect(() => {
    reload();
  }, [session.state, session.messages.length]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!data) return null;
  const entries = [
    ...data.yours.map((c) => ({ scope: "yours" as const, id: c.id, command: c.command, running: c.running, failed: c.failed, output: c.output, state: c.state })),
  ];
  const agent = data.commands.map((c) => ({ scope: "agent" as const, id: c.id, command: c.command, running: c.running, failed: c.failed, output: c.output, state: c.outcome }));
  const jobs = data.jobs.map((j) => ({ scope: "job" as const, id: j.id, command: j.command, running: j.running, failed: false, output: j.output, state: j.state }));
  const all = [...entries, ...jobs, ...agent];
  const current = all.find((e) => pick && e.scope === pick.scope && e.id === pick.id) ?? all[0];

  const run = async () => {
    const text = line.trim();
    if (!text || !data.canRun) return;
    setLine("");
    const reply = await post<{ ok: boolean }>(`/api/sessions/${session.id}/terminal/run`, { text, background });
    reload();
    if (reply.ok) setPick({ scope: "yours", id: data.nextId });
  };
  const remove = async (entry: { id: string }) => {
    await del(`/api/sessions/${session.id}/terminal/yours/${entry.id}`);
    setPick(null);
    reload();
  };
  const clear = async () => {
    await del(`/api/sessions/${session.id}/terminal/yours`);
    setPick(null);
    reload();
  };
  const stop = async (entry: { scope: string; id: string }) => {
    await post(`/api/sessions/${session.id}/terminal/stop`, { scope: entry.scope === "yours" ? "yours" : "job", target: entry.id });
    reload();
  };

  const section = (title: string, rows: typeof all) =>
    rows.length > 0 && (
      <div className="group">
        <h4 className="row between">
          {title}
          {rows[0]?.scope === "yours" && rows.some((e) => !e.running) && (
            <Button kind="link" title={T("DESKTOP_TERMINAL_DELETE_ALL_TIP")} onClick={() => void clear()}>{T("DESKTOP_TERMINAL_DELETE_ALL")}</Button>
          )}
        </h4>
        {rows.map((e) => (
          <button key={e.scope + e.id} type="button" className={`cmd ${current === e ? "on" : ""}`} onClick={() => setPick({ scope: e.scope, id: e.id })}>
            <span className={`dot ${e.running ? "running" : e.failed ? "problem" : "done"}`} aria-hidden="true" />
            <code className="cmd-text">{e.command}</code>
          </button>
        ))}
      </div>
    );

  return (
    <div className="terminal split">
      <div className="list-pane">
        {all.length === 0 && <p className="muted pad">{T("DESKTOP_TERMINAL_NONE")}</p>}
        {section(T("DESKTOP_TERMINAL_YOURS"), entries)}
        {section(T("DESKTOP_TERMINAL_JOBS"), jobs)}
        {section(T("DESKTOP_TERMINAL_COMMANDS"), agent)}
      </div>
      <div className="detail-pane term-detail">
        <div className="term-body">
        {current ? (
          <>
            <div className="pane-head">
              <code className="break">{current.command}</code>
              <div className="row">
                <Badge tone={current.running ? "active" : current.failed ? "err" : "ok"}>{current.state || (current.running ? L("DESKTOP_TERMINAL_STATE", "running") : "")}</Badge>
                {current.running && current.scope !== "agent" && (
                  <Button kind="danger" onClick={() => void stop(current)}>{T("DESKTOP_TERMINAL_STOP")}</Button>
                )}
                {!current.running && current.scope === "yours" && (
                  <Button title={T("DESKTOP_TERMINAL_DELETE_TIP")} onClick={() => void remove(current)}>{T("DESKTOP_TERMINAL_DELETE")}</Button>
                )}
              </div>
            </div>
            <pre className="output">{current.output || T("DESKTOP_TERMINAL_NO_OUTPUT")}</pre>
          </>
        ) : (
          <Empty icon="terminal" title={T("DESKTOP_TERMINAL_TITLE")} text={T("DESKTOP_TERMINAL_PICK")} />
        )}
        </div>
        <form
          className="term-input"
          onSubmit={(e) => {
            e.preventDefault();
            void run();
          }}
        >
          <input value={line} onChange={(e) => setLine(e.target.value)} disabled={!data.canRun} placeholder={data.reason || T("DESKTOP_TERMINAL_INPUT")} aria-label={T("DESKTOP_TERMINAL_INPUT")} spellCheck={false} />
          <label className="check small">
            <input type="checkbox" checked={background} onChange={(e) => setBackground(e.target.checked)} />
            {T("DESKTOP_TERMINAL_BACKGROUND")}
          </label>
          <Button kind="primary" type="submit" disabled={!data.canRun || !line.trim()}>{T("DESKTOP_TERMINAL_RUN")}</Button>
        </form>
      </div>
    </div>
  );
}
