// The review: every file this session changed, one diff under the other, with keep or put back for
// each changed place and for the whole file. Beside it what the agent said it did and what the
// harness did meanwhile. Keeping only marks a change (it is on disk already); putting it back asks
// first and happens at once.
import { useEffect, useRef, useState } from "react";
import { post } from "./api";
import { useApp } from "./ctx";
import { useConfirm } from "./Dialog";
import { SplitDiff } from "./DiffView";
import { Markdown } from "./markdown";
import { L, T } from "./texts";
import type { DiffRow, Review, Session } from "./types";
import { Button, Empty, Icon, useResource } from "./ui";

interface Detail {
  path: string;
  rows: DiffRow[];
  cut: string;
  tooLong: boolean;
  /** One key per box of `rows`; "" for a box that cannot be decided alone. */
  hunks: string[];
}

type Item = Review["items"][number];

const short = (path: string) => path.split("/").slice(-2).join("/");

export function ChangesView({ session }: { session: Session }) {
  const app = useApp();
  const [dialog, confirm] = useConfirm();
  const [picked, setPicked] = useState("");
  const [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  const diffs = useRef<HTMLDivElement>(null);
  const jumped = useRef(false); // the list chose the file: scrolling follows again once the reader scrolls
  const { data, reload } = useResource<Review>(`/api/sessions/${session.id}/review`, {}, session.changes + (session.running ? 1000 : 0));
  const [marked, setMarked] = useState<Review | null>(null); // the answer to a "keep", until the folder is read again
  useEffect(() => setMarked(null), [data, session.id]);
  const review = data && (marked ?? data);

  useEffect(() => {
    setError("");
    setPicked("");
  }, [session.id]);

  if (!review) return null;
  if (review.busy || review.items.length === 0) {
    return (
      <div className="changes">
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
        <Reverted items={review.history} />
      </div>
    );
  }

  const current = review.items.some((i) => i.path === picked) ? picked : review.items[0]!.path;
  const open = review.items.filter((i) => !i.kept);
  const section = (path: string) => diffs.current?.querySelector<HTMLElement>(`[data-path="${CSS.escape(path)}"]`);
  const go = (path: string) => {
    jumped.current = true;
    setPicked(path);
    section(path)?.scrollIntoView({ block: "start" });
  };
  const follow = () => {
    const box = diffs.current;
    if (!box || jumped.current) return;
    const top = box.getBoundingClientRect().top + 60;
    const passed = [...box.querySelectorAll<HTMLElement>("[data-path]")].filter((e) => e.getBoundingClientRect().top <= top);
    setPicked(passed[passed.length - 1]?.dataset.path ?? "");
  };
  const reads = () => {
    jumped.current = false;
  };

  const putBack = async (path: string, body: Record<string, unknown>) => {
    setWorking(true);
    try {
      const reply = await post<{ error: string | null }>(`/api/sessions/${session.id}/review/${path}`, body);
      setError(reply.error ?? "");
    } finally {
      await reload(); // what is shown is on disk again before the next decision
      setWorking(false);
    }
  };
  const mark = async (body: Record<string, unknown>) => {
    setError("");
    setMarked(await post<Review>(`/api/sessions/${session.id}/review/accept`, body));
  };
  const reject = async (item: Item, hunk?: string) => {
    const words = hunk
      ? { title: T("DESKTOP_REJECT_HUNK_TITLE"), text: item.rejectHunkText, yes: T("DESKTOP_REJECT_HUNK_TITLE") }
      : { title: T("DESKTOP_REJECT_TITLE"), text: item.rejectText, yes: T("DESKTOP_REJECT_YES") };
    if (await confirm({ ...words, no: T("DESKTOP_CLOSE_NO") })) await putBack("reject", { path: item.path, hunk: hunk ?? null });
  };
  const keep = (item: Item, on: boolean, hunk?: string) => void mark({ path: item.path, keep: on, hunk: hunk ?? null });
  const rejectRest = async () => {
    if (await confirm({ title: T("DESKTOP_REJECT_REST"), text: review.rejectRestText, yes: T("DESKTOP_REJECT_REST_YES"), no: T("DESKTOP_CLOSE_NO") })) await putBack("reject-rest", {});
  };

  return (
    <div className="changes review">
      {dialog}
      <div className="rv-top">
        <h1 title={session.title}>{session.title}</h1>
        {session.steps > 0 && (
          <span className="t2 num">
            {T("DESKTOP_HEAD_STEP")} {session.steps}
            {session.duration && ` · ${session.duration}`}
          </span>
        )}
        <span className="grow" />
        <span className="t2">{review.commands}</span>
      </div>
      {error && <p className="note err rv-error" role="alert">{error}</p>}
      <div className="rv">
        <nav className="rv-files" aria-label={T("DESKTOP_REVIEW_TITLE")}>
          <h3 className="cap rule">
            {review.items.length} {T("DESKTOP_HEAD_FILES_CHANGED")}
          </h3>
          {review.items.map((item) => {
            const decided = item.kept ? "kept" : item.keptHunks.length > 0 ? "some" : "open";
            const state = L("DESKTOP_REVIEW_STATES", decided);
            return (
              <button key={item.path} type="button" className={item.path === current ? "frow bk" : "frow"} aria-current={item.path === current} title={`${item.path} · ${item.status} · ${state}`} onClick={() => go(item.path)}>
                <span className={`fstate ${decided}`} role="img" aria-label={state} />
                <span className="fn">{short(item.path)}</span>
                <Counts item={item} />
              </button>
            );
          })}
          <Reverted items={review.history} />
        </nav>
        <div className="rv-diff" ref={diffs} onScroll={follow} onWheel={reads} onPointerDown={reads} onKeyDown={reads}>
          {review.items.map((item) => (
            <section key={item.path} data-path={item.path} aria-label={item.path}>
              <header className="dv-h">
                <b title={item.path}>{item.path}</b>
                <Counts item={item} />
                {item.code !== "M" && <span className="t2">{item.status}</span>}
                <span className="grow" />
                {/* a file with one changed place is decided there */}
                {item.hunks !== 1 && (
                  <Decide
                    back={T(item.hunks ? "DESKTOP_REJECT_YES" : "DESKTOP_REJECT")}
                    keep={T(item.hunks ? "DESKTOP_ACCEPT_FILE" : "DESKTOP_ACCEPT")}
                    kept={item.kept}
                    disabled={working}
                    fixed={!item.revertable}
                    onBack={() => void reject(item)}
                    onKeep={() => keep(item, !item.kept)}
                  />
                )}
              </header>
              {item.note ? (
                <p className="muted">{item.note}</p>
              ) : (
                <FileDiff session={session.id} item={item} disabled={working} onBack={(hunk) => void reject(item, hunk)} onKeep={(hunk, on) => keep(item, on, hunk)} />
              )}
            </section>
          ))}
          <div className="rv-end" />
        </div>
        <Side session={session} review={review} />
      </div>
      <footer className="rv-foot">
        <b>{review.decided}</b>
        <span className="t2">{T("DESKTOP_REVIEW_FOOT")}</span>
        <span className="grow" />
        <Button kind="ghost" disabled={working || !open.some((i) => i.revertable)} onClick={() => void rejectRest()}>{T("DESKTOP_REJECT_REST")}</Button>
        <Button kind="primary" disabled={working || open.length === 0} onClick={() => void mark({ path: null })}>{T("DESKTOP_ACCEPT_ALL")}</Button>
      </footer>
    </div>
  );
}

function Counts({ item }: { item: Item }) {
  return (
    <span className="pm">
      {item.added > 0 && <span className="okc">+{item.added}</span>}
      {item.removed > 0 && <span className="errc">−{item.removed}</span>}
    </span>
  );
}

interface DecideProps {
  back: string;
  keep: string;
  kept: boolean;
  disabled: boolean;
  /** It cannot be put back, only kept. */
  fixed: boolean;
  onBack: () => void;
  onKeep: () => void;
}

function Decide({ back, keep, kept, disabled, fixed, onBack, onKeep }: DecideProps) {
  return (
    <div className="hact">
      <button type="button" disabled={disabled || fixed} onClick={onBack}>
        <Icon name="back" size={12} />
        {back}
      </button>
      <button type="button" disabled={disabled} aria-pressed={kept} onClick={onKeep}>
        <Icon name="check" size={12} />
        {keep}
      </button>
    </div>
  );
}

interface FileDiffProps {
  session: string;
  item: Item;
  disabled: boolean;
  onBack: (hunk: string) => void;
  onKeep: (hunk: string, on: boolean) => void;
}

/** A file's diff, asked for when it comes into sight: a session may have changed hundreds. */
function FileDiff({ session, item, disabled, onBack, onKeep }: FileDiffProps) {
  const box = useRef<HTMLDivElement>(null);
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    if (seen || !box.current) return;
    const watch = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && setSeen(true));
    watch.observe(box.current);
    return () => watch.disconnect();
  }, [seen]);
  const { data: fresh } = useResource<Detail>(seen ? `/api/sessions/${session}/review/file` : null, { path: item.path, v: item.version });
  // While the file is read again its last diff stays, so the page does not jump.
  const last = useRef<Detail | null>(null);
  useEffect(() => {
    if (fresh) last.current = fresh;
  }, [fresh]);
  const data = fresh ?? last.current;
  if (!data) return <div ref={box} className="rv-wait" />;
  if (data.tooLong) return <p className="muted">{L("DESKTOP_CHANGE_NOTES", "long")}</p>;
  const head = (place: number) => {
    const hunk = data.hunks[place];
    if (!hunk) return null;
    const kept = item.keptHunks.includes(hunk);
    return (
      <div className="hunk-h">
        <Decide back={T("DESKTOP_REJECT")} keep={T("DESKTOP_ACCEPT")} kept={kept} disabled={disabled || !fresh} fixed={!item.revertable} onBack={() => onBack(hunk)} onKeep={() => onKeep(hunk, !kept)} />
      </div>
    );
  };
  return <SplitDiff rows={data.rows} cut={data.cut} head={head} />;
}

function Side({ session, review }: { session: Session; review: Review }) {
  const app = useApp();
  const said = session.messages.filter((m) => m.kind === "agent").pop();
  const share = review.harness;
  return (
    <aside className="rv-side">
      {said && (
        <section>
          <h3 className="cap rule">{T("DESKTOP_REVIEW_WHAT")}</h3>
          <Markdown text={said.text} />
        </section>
      )}
      {share && (
        <section>
          <h3 className="cap rule">{T("DESKTOP_REVIEW_SHARE")}</h3>
          <p>{share.text}</p>
          <div className="eff-bars" aria-hidden="true">
            {session.strip.slice(1).map((step) => (
              <i key={step.n} className={step.marks.length > 0 ? "on" : ""} />
            ))}
          </div>
          <ul className="plain eff">
            {share.layers.map((layer) => (
              <li key={layer.layer}>
                <b>{layer.title}</b>
                <span>
                  {layer.count} {T("DESKTOP_RAY_TIMES")}
                </span>
                <span className="num">{layer.effect}</span>
              </li>
            ))}
          </ul>
          <button type="button" className="btn sm ghost" onClick={() => app.go({ page: "session", id: session.id, view: "compare" })}>
            {T("DESKTOP_REVIEW_COMPARE")}
            <Icon name="chevr" size={12} />
          </button>
        </section>
      )}
    </aside>
  );
}

function Reverted({ items }: { items: Review["history"] }) {
  const back = items.filter((entry) => entry.verdict !== "accepted").slice(0, 8);
  if (back.length === 0) return null;
  return (
    <div className="history">
      <h3 className="cap rule">{T("DESKTOP_REVIEW_HISTORY")}</h3>
      <ul className="plain small">
        {back.map((entry, index) => (
          <li key={index} className="muted">
            {entry.text}
          </li>
        ))}
      </ul>
    </div>
  );
}
