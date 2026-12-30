// The tasks of the working folder: which folder it is, the box to write the next job in, the tasks
// that run or wait for you, those that ended, and the other folders. Every row carries its step
// line: a notch per step, a tall amber one where the harness stepped in, a red one where a tool failed.
import { useEffect, useRef, useState } from "react";
import { post } from "./api";
import { Composer } from "./Composer";
import { useApp, type Route } from "./ctx";
import "./tasks.css";
import { L, T } from "./texts";
import type { Home, ProjectRow, TaskRow, Tasks } from "./types";
import { Button, Icon, IconButton, useResource, type IconName } from "./ui";

const SHOWN = 8; // ended tasks shown before "show all"
const NOTCHES = 42; // what the step line has room for: a longer task shares notches

/** `writing` is set when a new task was asked for: a new object each time, so every press focuses the box. */
export function TasksView({ writing }: { writing: Route | undefined }) {
  const app = useApp();
  // An open task's row follows its steps: every new notch reads the list again.
  const steps = Object.values(app.sessions).reduce((sum, s) => sum + s.strip.length, 0);
  const { data: home } = useResource<Home>("/api/home", {}, app.ticks.home + app.ticks.project);
  const { data: tasks } = useResource<Tasks>("/api/tasks", {}, app.ticks.sidebar + app.ticks.home + app.ticks.project + steps);
  const { data: folders, reload } = useResource<{ projects: ProjectRow[]; canAdd: boolean }>("/api/projects", {}, app.ticks.home + app.ticks.project);
  const [all, setAll] = useState(false);
  const [failed, setFailed] = useState("");
  const [sending, setSending] = useState(false);
  const [sendFailed, setSendFailed] = useState<string>();
  const page = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!writing || !home) return;
    page.current?.scrollTo({ top: 0 });
    box.current?.querySelector("textarea")?.focus();
  }, [writing, home === null]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!home) return <div className="page" />;
  const folder = home.project;

  const start = async (text: string): Promise<boolean> => {
    if (sending) return false;
    setSending(true);
    try {
      const reply = await post<{ id: string | null }>("/api/sessions", { text });
      if (!reply.id) {
        setSendFailed(T("DESKTOP_REVIEW_REVERTING"));
        return false;
      }
      app.go({ page: "session", id: reply.id, view: "work" });
      return true;
    } catch {
      setSendFailed(T("DESKTOP_LINK_LOST"));
      return false;
    } finally {
      setSending(false);
    }
  };
  const open = async (path: string) => {
    const reply = await post<{ ok: boolean }>("/api/projects/open", { path });
    setFailed(reply.ok ? "" : T("DESKTOP_PROJECT_FAILED"));
    if (!reply.ok) return;
    setAll(false);
    app.bump();
    page.current?.scrollTo({ top: 0 });
  };
  const change = async () => {
    const path = await window.openhood?.pickFolder(T("DESKTOP_PROJECT_PICK"));
    if (path) await open(path);
  };
  const show = async () => {
    const shown = await window.openhood?.openFolder?.(folder.path);
    setFailed(shown ? "" : T("DESKTOP_FOLDER_SHOW_FAILED"));
  };
  const remove = async (path: string) => {
    await post("/api/projects/remove", { path });
    reload();
  };
  const goTo = (task: TaskRow) => {
    if (task.id) app.go({ page: "session", id: task.id, view: task.state === "review" ? "changes" : "work" });
    else void app.openSaved(task.key);
  };

  const ended = tasks?.done ?? [];
  const others = folders?.projects.filter((p) => !p.active) ?? [];
  return (
    <div className="page" ref={page}>
      <div className="tasks">
        <section className="cwd bk" aria-label={T("DESKTOP_PLATE_CAP")}>
          <div className="cwd-text">
            <span className="cap">{T("DESKTOP_PLATE_CAP")}</span>
            <h1>{folder.name}</h1>
            <span className="path" title={folder.path}>
              {[folder.shown, folder.git?.line].filter(Boolean).join("  ·  ")}
            </span>
          </div>
          {window.openhood && (
            <div className="acts">
              {folders?.canAdd && (
                <Button icon="swap" onClick={() => void change()}>
                  {T("DESKTOP_FOLDER_CHANGE")}
                </Button>
              )}
              <Button kind="ghost" icon="open" onClick={() => void show()}>
                {T("DESKTOP_FOLDER_SHOW")}
              </Button>
            </div>
          )}
        </section>
        <div className="hbox" ref={box}>
          <Composer
            onSend={start}
            placeholder={T("DESKTOP_HOME_PLACEHOLDER")}
            errorText={sendFailed}
            sendLabel={T("DESKTOP_START")}
            seed={app.seed}
            chips={
              <>
                <button type="button" className="chip" onClick={() => app.go({ page: "settings" })} title={T("DESKTOP_MODEL_TIP")}>
                  <b>{home.model}</b>
                </button>
                <button type="button" className="chip" onClick={() => app.go({ page: "settings" })} title={T("DESKTOP_PERMISSION_TIP")}>
                  {home.permission}
                </button>
                <button type="button" className="chip" onClick={() => app.go({ page: "layers" })} title={T("DESKTOP_LAYERS_TIP")}>
                  {home.layers}
                </button>
              </>
            }
          />
        </div>
        {failed && <p className="note err" role="alert">{failed}</p>}

        {tasks && tasks.open.length > 0 && (
          <section className="tgroup">
            <h2 className="cap rule">
              {T("DESKTOP_TASKS_OPEN")} · {tasks.open.length}
            </h2>
            {tasks.open.map((task) => (
              <Row key={task.id ?? task.key} task={task} onOpen={goTo} />
            ))}
          </section>
        )}

        {tasks && (
          <section className="tgroup">
            <h2 className="cap rule">
              {T("DESKTOP_TASKS_DONE")} · {ended.length}
              {ended.length > 0 && (
                <span className="legend">
                  <span className="tline" aria-hidden="true">
                    <i /><i /><i className="h" /><i />
                  </span>
                  {T("DESKTOP_TASKS_LEGEND")}
                </span>
              )}
            </h2>
            {ended.length === 0 && <p className="muted">{T("DESKTOP_TASKS_NONE")}</p>}
            {(all ? ended : ended.slice(0, SHOWN)).map((task, index) => (
              <Row key={`${task.key}-${ended.length - index}`} task={task} onOpen={goTo} />
            ))}
            {ended.length > SHOWN && (
              <button type="button" className="btn sm ghost" aria-expanded={all} onClick={() => setAll(!all)}>
                {T(all ? "DESKTOP_TASKS_LESS" : "DESKTOP_TASKS_MORE")}
              </button>
            )}
          </section>
        )}

        {others.length > 0 && (
          <section className="tgroup">
            <h2 className="cap rule">{T("DESKTOP_FOLDER_OTHERS")}</h2>
            {others.map((p) => (
              <div key={p.path} className="prow-wrap">
                <button type="button" className="prow" disabled={!p.exists || !folders?.canAdd} title={T("DESKTOP_FOLDER_GO")} onClick={() => void open(p.path)}>
                  <Icon name="folder" size={14} />
                  <b>{p.name}</b>
                  <span className="path" title={p.path}>
                    {p.shown}
                  </span>
                  <span>{p.meta}</span>
                  <Icon name="chevr" size={14} />
                </button>
                {!p.inUse && <IconButton icon="x" title={T("DESKTOP_PROJECT_REMOVE_TIP")} onClick={() => void remove(p.path)} />}
              </div>
            ))}
          </section>
        )}
      </div>
    </div>
  );
}

const STATE_ICON: Record<string, [IconName, string]> = {
  ask: ["q", "warnc"],
  review: ["diff", "warnc"],
  done: ["check", "t2"],
  stopped: ["stop", "t2"],
  problem: ["x", "errc"],
};

function Row({ task, onOpen }: { task: TaskRow; onOpen: (task: TaskRow) => void }) {
  const state = L("DESKTOP_TASK_STATES", task.state);
  const [icon, tone] = STATE_ICON[task.state] ?? ["check", "t2"];
  return (
    <button type="button" className="trow" onClick={() => onOpen(task)}>
      <span className={`ticon ${tone}`} role="img" aria-label={state} title={state}>
        {task.state === "run" ? <span className="lamp live" /> : <Icon name={icon} size={14} />}
      </span>
      <span className="tt" title={task.text}>
        {task.text}
        <span className="ts">{task.sub}</span>
      </span>
      <StepLine task={task} />
      <span className="r">{task.time}</span>
      <span className="r">{task.cost}</span>
    </button>
  );
}

/** Steps 0 to the last one, as on the strip. One that is too long is drawn in groups of steps. */
export function StepLine({ task }: { task: Pick<TaskRow, "steps" | "harness" | "failed" | "line"> }) {
  if (task.steps === 0) return <span />;
  const total = task.steps + 1;
  const group = Math.ceil(total / NOTCHES);
  const marked = (steps: number[]) => new Set(steps.map((n) => Math.floor(n / group)));
  const harness = marked(task.harness);
  const failed = marked(task.failed);
  return (
    <span className="tline" role="img" aria-label={task.line} title={task.line}>
      {Array.from({ length: Math.ceil(total / group) }, (_, i) => (
        <i key={i} className={harness.has(i) ? "h" : failed.has(i) ? "f" : ""} />
      ))}
    </span>
  );
}
