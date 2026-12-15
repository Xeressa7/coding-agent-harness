// The session's working view: the conversation with permission and question cards, the box to
// write in, and the context panel (stages, plan, touched files, usage, git).
import { useEffect, useRef, useState } from "react";
import { post } from "./api";
import { Composer } from "./Composer";
import { DiffView } from "./DiffView";
import { Markdown } from "./markdown";
import { L, T } from "./texts";
import type { Session } from "./types";
import { Button, Empty, Icon, IconButton } from "./ui";

export function WorkView({ session }: { session: Session }) {
  const [panel, setPanel] = useState(true);
  const end = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [session.messages, session.permission, session.question]);

  const send = (text: string) => void post(`/api/sessions/${session.id}/send`, { text });
  const decide = (choice: string) => void post(`/api/sessions/${session.id}/permission`, { choice });
  const asking = session.question !== null;

  return (
    <div className={`work ${panel ? "with-panel" : ""}`}>
      <div className="chat">
        <div className="chat-scroll">
          <div className="column">
            {session.messages.length === 0 && <Empty icon="work" title={T("DESKTOP_SESSION_EMPTY_TITLE")} text={T("DESKTOP_SESSION_EMPTY_TEXT")} />}
            {session.messages.map((message, index) => (
              <Message key={index} kind={message.kind} text={message.text} />
            ))}
            {session.permission && (
              <section className="card ask-card" aria-label={T("NATIVE_PERMISSION_TITLE")}>
                <h3 className="card-title">{session.permission.title}</h3>
                {session.permission.diff && <DiffView rows={session.permission.diff} />}
                <div className="row">
                  <Button kind="primary" onClick={() => decide("allow")}>{T("PERM_ALLOW")}</Button>
                  <Button onClick={() => decide("always")}>{T("PERM_ALWAYS")}</Button>
                  <Button kind="danger" onClick={() => decide("deny")}>{T("PERM_DENY")}</Button>
                </div>
              </section>
            )}
            {session.question && (
              <div className="chips wrap">
                {session.question.options.map((option) => (
                  <button key={option} type="button" className="chip" onClick={() => send(option)}>
                    {option}
                  </button>
                ))}
              </div>
            )}
            {session.running && !session.permission && !session.question && session.status && (
              <p className="working" role="status">
                <span className="pulse" aria-hidden="true" /> {session.status}
              </p>
            )}
            {session.warning && <p className="warn-line">{session.warning}</p>}
            <div ref={end} />
          </div>
        </div>
        <div className="chat-foot">
          <Composer
            onSend={send}
            placeholder={asking ? T("DESKTOP_QUESTION_PLACEHOLDER") : T("NATIVE_PLACEHOLDER")}
            disabled={session.running && !asking}
            hint={T("DESKTOP_COMPOSER_BUSY")}
            stop={session.running && !asking ? { onStop: () => void post(`/api/sessions/${session.id}/stop`) } : null}
          />
        </div>
      </div>

      {panel ? (
        <aside className="context" aria-label={T("DESKTOP_PANEL_CONTEXT")}>
          <div className="context-head">
            <strong>{T("DESKTOP_PANEL_CONTEXT")}</strong>
            <IconButton icon="panel" title={T("DESKTOP_PANEL_HIDE")} onClick={() => setPanel(false)} active />
          </div>
          <Context session={session} />
        </aside>
      ) : (
        <div className="panel-open">
          <IconButton icon="panel" title={T("DESKTOP_PANEL_SHOW")} onClick={() => setPanel(true)} />
        </div>
      )}
    </div>
  );
}

function Message({ kind, text }: { kind: Session["messages"][number]["kind"]; text: string }) {
  if (kind === "user") return <div className="bubble user">{text}</div>;
  if (kind === "agent") return <div className="agent"><Markdown text={text} /></div>;
  if (kind === "question") return <div className="card ask-card"><Markdown text={text} /></div>;
  return <p className={kind === "error" ? "note err" : "note"}>{text}</p>;
}

function Context({ session }: { session: Session }) {
  return (
    <div className="context-body">
      <section>
        <h4>{T("DESKTOP_CURRENT_TASK")}</h4>
        <p className={session.running ? "" : "muted"}>{session.status || T("DESKTOP_CURRENT_TASK_NONE")}</p>
      </section>
      <section>
        <h4>{T("DESKTOP_STAGES_TITLE")}</h4>
        {session.stages.length === 0 ? (
          <p className="muted small">{T("DESKTOP_STAGES_NONE")}</p>
        ) : (
          <ol className="stages">
            {session.stages.map((stage, index) => (
              <li key={index} className={stage.status}>
                <span className="stage-mark" aria-hidden="true">
                  {stage.status === "done" ? <Icon name="check" size={12} /> : null}
                </span>
                <span className="stage-text">
                  <span>{L("DESKTOP_STAGE_LABELS", stage.key)}</span>
                  {stage.target && <span className="muted small break">{stage.target}</span>}
                </span>
                {stage.count > 1 && <span className="count">{stage.count}</span>}
              </li>
            ))}
          </ol>
        )}
      </section>
      <section>
        <h4>{T("DESKTOP_PLAN_TITLE")}</h4>
        {session.plan.length === 0 ? (
          <p className="muted small">{T("DESKTOP_PLAN_NONE")}</p>
        ) : (
          <ul className="plain small">
            {session.plan.map((step, index) => (
              <li key={index}>{step}</li>
            ))}
          </ul>
        )}
      </section>
      <section>
        <h4>{T("DESKTOP_MEMORY_TITLE")}</h4>
        {session.memory.length === 0 ? (
          <p className="muted small">{T("DESKTOP_MEMORY_NONE")}</p>
        ) : (
          <ul className="plain small">
            {session.memory.map((line, index) => (
              <li key={index} className="break">{line}</li>
            ))}
          </ul>
        )}
      </section>
      <section>
        <h4>{T("DESKTOP_FILES_TITLE")}</h4>
        {session.touched.length === 0 ? (
          <p className="muted small">{T("DESKTOP_FILES_NONE")}</p>
        ) : (
          <ul className="plain small">
            {session.touched.map((file) => (
              <li key={file.path} className="touched">
                <span className="break">{file.path}</span>
                <span className="muted">{file.marks}</span>
              </li>
            ))}
          </ul>
        )}
      </section>
      <section>
        <h4>{T("DESKTOP_USAGE_TITLE")}</h4>
        {session.tokens ? (
          <p className="small">
            {session.tokens}
            {session.cost && <span className="muted"> · {session.cost}</span>}
          </p>
        ) : (
          <p className="muted small">{T("DESKTOP_USAGE_NONE")}</p>
        )}
      </section>
      <section>
        <h4>{T("DESKTOP_GIT_TITLE")}</h4>
        <p className="small">{session.git ? session.git.line : T("DESKTOP_NO_GIT")}</p>
      </section>
    </div>
  );
}
