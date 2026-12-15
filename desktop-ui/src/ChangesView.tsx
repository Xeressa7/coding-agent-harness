// What the agent changed in this session: a file list with +/- counts, the selected file's diff,
// and accept or put-the-file-back for each. Accepting only hides a change (the file is on disk).
import { useEffect, useState } from "react";
import { post } from "./api";
import { useApp } from "./ctx";
import { useConfirm } from "./Dialog";
import { DiffView } from "./DiffView";
import { L, T } from "./texts";
import type { DiffRow, Review, Session } from "./types";
import { Button, Empty, Icon, useResource } from "./ui";

interface Detail {
  path: string;
  rows: DiffRow[];
  cut: string;
  tooLong: boolean;
}

export function ChangesView({ session }: { session: Session }) {
  const app = useApp();
  const [dialog, confirm] = useConfirm();
  const [picked, setPicked] = useState("");
  const [error, setError] = useState("");
  const { data: review, reload } = useResource<Review>(`/api/sessions/${session.id}/review`, {}, session.changes + (session.running ? 1000 : 0));
  const paths = review?.items.map((i) => i.path) ?? [];
  const current = paths.includes(picked) ? picked : (paths[0] ?? "");
  const { data: detail } = useResource<Detail>(current ? `/api/sessions/${session.id}/review/file` : null, { path: current });

  useEffect(() => {
    setError("");
  }, [session.id]);

  if (!review) return null;
  const item = review.items.find((i) => i.path === current);

  const reject = async (path: string, text: string) => {
    if (!(await confirm({ title: T("DESKTOP_REJECT_TITLE"), text, yes: T("DESKTOP_REJECT_YES"), no: T("DESKTOP_CLOSE_NO") }))) return;
    const reply = await post<{ error: string | null }>(`/api/sessions/${session.id}/review/reject`, { path });
    setError(reply.error ?? "");
    reload();
  };
  const accept = async (path: string | null) => {
    await post(`/api/sessions/${session.id}/review/accept`, { path });
    reload();
  };

  if (review.busy || review.items.length === 0) {
    return (
      <div className="changes">
        {dialog}
        <Empty
          icon="changes"
          title={review.busy ? T("DESKTOP_REVIEW_TITLE") : T("DESKTOP_REVIEW_NONE")}
          text={review.busy ? T("DESKTOP_REVIEW_RUNNING") : review.message || T("DESKTOP_REVIEW_EMPTY_TEXT")}
          action={review.busy ? undefined : { label: T("DESKTOP_REVIEW_ASK"), onClick: () => app.suggest(T("DESKTOP_REVIEW_PROMPT")) }}
        />
        {!review.busy && (
          <div className="row center">
            <Button icon="refresh" onClick={reload}>{T("DESKTOP_REVIEW_REFRESH")}</Button>
          </div>
        )}
        {review.history.length > 0 && <History items={review.history} />}
      </div>
    );
  }

  return (
    <div className="changes split">
      {dialog}
      <div className="list-pane">
        <div className="pane-head">
          <span className="muted small">{review.totals}</span>
          <Button kind="link" onClick={() => void accept(null)}>{T("DESKTOP_ACCEPT_ALL")}</Button>
        </div>
        <ul className="plain files">
          {review.items.map((file) => (
            <li key={file.path}>
              <button type="button" className={`file ${file.path === current ? "on" : ""}`} onClick={() => setPicked(file.path)}>
                <span className={`status ${file.code}`}>{file.status}</span>
                <span className="file-path break">{file.path}</span>
                <span className="delta"><span className="plus">+{file.added}</span> <span className="minus">−{file.removed}</span></span>
              </button>
            </li>
          ))}
        </ul>
        {review.history.length > 0 && <History items={review.history} />}
      </div>
      <div className="detail-pane">
        {item && (
          <>
            <div className="pane-head">
              <strong className="break">{item.path}</strong>
              <div className="row">
                <Button icon="check" onClick={() => void accept(item.path)}>{T("DESKTOP_ACCEPT")}</Button>
                <Button kind="danger" disabled={!item.revertable} onClick={() => void reject(item.path, item.rejectText)}>{T("DESKTOP_REJECT")}</Button>
              </div>
            </div>
            {error && <p className="note err pad">{error}</p>}
            {item.note && <p className="muted pad">{item.note}</p>}
            {detail && !item.note && (detail.tooLong ? <p className="muted pad">{L("DESKTOP_CHANGE_NOTES", "long")}</p> : <DiffView rows={detail.rows} cut={detail.cut} />)}
          </>
        )}
      </div>
    </div>
  );
}

function History({ items }: { items: Review["history"] }) {
  return (
    <div className="history">
      <h4>{T("DESKTOP_REVIEW_HISTORY")}</h4>
      <ul className="plain small">
        {items.slice(0, 8).map((entry, index) => (
          <li key={index} className="muted">
            <Icon name={entry.verdict === "accepted" ? "check" : "close"} size={12} /> {entry.text}
          </li>
        ))}
      </ul>
    </div>
  );
}
