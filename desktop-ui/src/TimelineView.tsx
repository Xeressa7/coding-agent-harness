// The session's tasks in order. Each one lists the files it changed (click for the diff) and has
// a way back: the project folder returns to how it was before that task, and that task and the
// later ones leave the timeline. The snapshot is taken before every task, so this is task by task.
import { useEffect, useState, type ReactNode } from "react";
import { post } from "./api";
import { useConfirm } from "./Dialog";
import { DiffView } from "./DiffView";
import { T } from "./texts";
import type { DiffRow, Session, Timeline } from "./types";
import { Badge, Button, Empty, useResource } from "./ui";

interface Detail {
  path: string;
  rows: DiffRow[];
  cut: string;
  tooLong: boolean;
}

/** Asks, then takes the folder back to before that task; `onDone` gets the answer in words. */
export function useRestore(sessionId: string, onDone: (text: string) => void): [ReactNode, (index: number, text: string) => Promise<void>] {
  const [dialog, confirm] = useConfirm();
  const restore = async (index: number, text: string) => {
    if (!(await confirm({ title: T("DESKTOP_TIMELINE_RESTORE_TITLE"), text, yes: T("DESKTOP_TIMELINE_RESTORE_YES"), no: T("DESKTOP_CLOSE_NO") }))) return;
    const reply = await post<{ ok: boolean; text: string }>(`/api/sessions/${sessionId}/timeline/restore`, { index });
    onDone(reply.text);
  };
  return [dialog, restore];
}

export function TimelineView({ session }: { session: Session }) {
  const [picked, setPicked] = useState<{ index: number; path: string } | null>(null);
  const [message, setMessage] = useState("");
  const tick = session.messages.length * 2 + (session.running ? 1 : 0);
  const { data, reload } = useResource<Timeline>(`/api/sessions/${session.id}/timeline`, {}, tick);
  const [dialog, restore] = useRestore(session.id, (text) => {
    setMessage(text);
    setPicked(null);
    reload();
  });
  const { data: detail } = useResource<Detail>(
    picked ? `/api/sessions/${session.id}/timeline/file` : null,
    picked ? { index: String(picked.index), path: picked.path } : {},
  );

  useEffect(() => {
    setPicked(null);
    setMessage("");
  }, [session.id]);

  if (!data) return null;
  if (!data.available || data.busy || data.steps.length === 0) {
    return (
      <div className="timeline">
        {message && <p className="note pad">{message}</p>}
        <Empty
          icon="history"
          title={data.busy ? T("DESKTOP_TIMELINE_TITLE") : T("DESKTOP_TIMELINE_EMPTY")}
          text={!data.available ? T("DESKTOP_TIMELINE_OFF") : data.busy ? T("DESKTOP_REVIEW_RUNNING") : data.note || T("DESKTOP_TIMELINE_EMPTY_TEXT")}
        />
      </div>
    );
  }

  return (
    <div className="timeline split">
      {dialog}
      <div className="list-pane">
        <div className="pane-head">
          <span className="muted small">{T("DESKTOP_TIMELINE_NOTE")}</span>
        </div>
        {data.note && <p className="muted small pad">{data.note}</p>}
        {message && <p className="note pad">{message}</p>}
        <ol className="plain steps">
          {data.steps.map((step) => (
            <li key={step.index} className="step">
              <span className="dot" aria-hidden="true" />
              <div className="step-body">
                <div className="row between">
                  <strong className="break">{step.label}</strong>
                  <span className="muted small">{step.time}</span>
                </div>
                {step.latest && <Badge tone="active">{T("DESKTOP_TIMELINE_LATEST")}</Badge>}
                {step.files.length === 0 && <span className="muted small">{T("DESKTOP_TIMELINE_NO_FILES")}</span>}
                <ul className="plain files">
                  {step.files.map((file) => (
                    <li key={file.path}>
                      <button type="button" className={`file ${picked?.index === step.index && picked.path === file.path ? "on" : ""}`} onClick={() => setPicked({ index: step.index, path: file.path })}>
                        <span className={`status ${file.code}`}>{file.status}</span>
                        <span className="file-path break">{file.path}</span>
                      </button>
                    </li>
                  ))}
                </ul>
                <Button kind="ghost" icon="history" onClick={() => void restore(step.index, step.restoreText)}>
                  {T("DESKTOP_TIMELINE_RESTORE")}
                </Button>
              </div>
            </li>
          ))}
        </ol>
      </div>
      <div className="detail-pane">
        {picked && detail && (
          <>
            <div className="pane-head">
              <strong className="break">{detail.path}</strong>
            </div>
            {detail.tooLong ? <p className="muted pad">{T("DESKTOP_TIMELINE_EMPTY_TEXT")}</p> : <DiffView rows={detail.rows} cut={detail.cut} />}
          </>
        )}
      </div>
    </div>
  );
}
