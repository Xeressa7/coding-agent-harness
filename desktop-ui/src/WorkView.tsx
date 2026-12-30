// The work area in Sade mode: the task's header, the conversation as rows (what you said, what the
// model said, what it did), the box to write in, and beside it the list of what the harness did.
import { useEffect, useRef, useState } from "react";
import { post } from "./api";
import { Composer } from "./Composer";
import { Head } from "./CrewArt";
import { useApp } from "./ctx";
import { useConfirm } from "./Dialog";
import { DiffView } from "./DiffView";
import { Markdown } from "./markdown";
import { useMeter } from "./Gauges";
import { useMode } from "./mode";
import { Ray } from "./Ray";
import { Strip } from "./Strip";
import { T, L } from "./texts";
import type { Message, OpenedRow, Plan, Session, ToolRow } from "./types";
import { Icon, IconButton, useResource } from "./ui";
import { VERB_ICON } from "./verbs";

/** A tool row, or a fold of several reads and searches in a row. */
type Block = { key: number; step?: number; to?: number } & ({ message: Message } | { found: ToolRow[] });

function blocksOf(messages: Message[]): Block[] {
  const out: Block[] = [];
  let run: ToolRow[] = [];
  let start = 0; // index of the first row of the run: it keys the fold, so a growing fold keeps its state
  const flush = () => {
    const step = messages[start]?.step;
    const to = messages[start + run.length - 1]?.step;
    if (run.length > 1) out.push({ key: start, step, to, found: run });
    else if (run.length === 1) out.push({ key: start, step, message: { kind: "tool", text: run[0]!.target, tool: run[0] } });
    run = [];
  };
  messages.forEach((message, index) => {
    const tool = message.tool;
    if (tool && (tool.verb === "read" || tool.verb === "search")) {
      if (run.length === 0) start = index;
      run.push(tool);
      return;
    }
    flush();
    out.push({ key: index, step: message.step, message });
  });
  flush();
  return out;
}

/** The step number beside a block: only where a new step begins, "2-4" for a fold of several. */
function stepName(blocks: Block[], index: number): string {
  const { step, to } = blocks[index]!;
  const before = blocks.slice(0, index).reverse().find((b) => b.step !== undefined);
  const seen = before?.to ?? before?.step;
  const end = to ?? step;
  if (!step || end === seen) return "";
  const from = step === seen ? step + 1 : step; // a fold may begin in the step above it
  return from === end ? String(from) : `${from}–${end}`;
}

/** Where the conversation goes for a step: its first row, else the last row before it. */
function blockAt(blocks: Block[], step: number, mark: number | null): number | null {
  const own = mark === null ? undefined : blocks.find((b) => "message" in b && b.message.n === mark);
  const first = own ?? blocks.find((b) => b.step !== undefined && b.step <= step && step <= (b.to ?? b.step));
  if (first) return first.key;
  const known = blocks.filter((b) => b.step !== undefined);
  const before = known.filter((b) => b.step! < step).pop();
  return (before ?? known[0])?.key ?? null;
}

function seconds(value: number | null): string {
  if (!value) return ""; // not known, or under a tenth of a second
  return `${String(value).replace(".", ",")} ${T("DESKTOP_FLOW_SECONDS")}`;
}

const QUIET_MS = 500; // silence before a letter may answer a permission card

export function WorkView({ session }: { session: Session }) {
  const app = useApp();
  const end = useRef<HTMLDivElement | null>(null);
  const chat = useRef<HTMLDivElement | null>(null);
  const [selected, setSelected] = useState<{ step: number; block: number | null } | null>(null); // null: the live end
  const [openRow, setOpenRow] = useState<number | null>(null);
  const mode = useMode();
  const meter = useMeter(session);
  const [stripOpen, setStripOpen] = useState(mode === "hood");
  useEffect(() => setStripOpen(mode === "hood"), [mode]);
  const follow = useRef(true); // the reader is at the end: new rows keep the end in sight
  const toEnd = () => {
    follow.current = true;
    setSelected(null);
  };
  useEffect(() => {
    toEnd();
    setOpenRow(null);
  }, [session.id]);
  useEffect(() => {
    if (session.running) toEnd(); // a new task starts the steps again
  }, [session.running, session.task]);
  const [dialog, confirm] = useConfirm();
  const [answering, setAnswering] = useState(false);
  const [answeredKey, setAnsweredKey] = useState<string | null>(null);
  const [answerFailed, setAnswerFailed] = useState(false);
  const questionKey = session.question
    ? JSON.stringify([session.question.question, session.question.options])
    : "";
  const currentQuestion = useRef(questionKey);
  currentQuestion.current = questionKey;
  const locked = answering || (session.question !== null && answeredKey === questionKey);
  useEffect(() => {
    // Looking at a step, or reading further up: leave it in sight.
    if (!selected && follow.current) end.current?.scrollIntoView({ block: "end" });
  }, [session.messages, selected]);
  const asks = session.permission ? `p${session.permission.id}` : questionKey;
  useEffect(() => {
    if (!selected && asks) end.current?.scrollIntoView({ block: "end" }); // a card waits for an answer
  }, [asks]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (selected) chat.current?.querySelector(".blk.sel")?.scrollIntoView({ block: "center" });
  }, [selected]);

  const send = async (text: string): Promise<boolean> => {
    try {
      const reply = await post<{ ok: boolean }>(`/api/sessions/${session.id}/send`, { text });
      return reply.ok;
    } catch {
      return false;
    }
  };
  const [seed, setSeed] = useState<{ text: string; n: number; before: boolean }>();
  const takeBack = async (text: string) => {
    const reply = await post<{ ok: boolean }>(`/api/sessions/${session.id}/take-back`, { text }).catch(() => null);
    if (reply?.ok) setSeed({ text, n: Date.now(), before: true });
  };
  const answer = async (option: string): Promise<void> => {
    if (locked) return;
    const key = questionKey;
    setAnswering(true);
    setAnswerFailed(false);
    const ok = await send(option);
    if (currentQuestion.current !== key) {
      setAnswering(false);
      return;
    }
    if (ok) {
      setAnsweredKey(key);
      setAnswering(false);
    } else {
      setAnswering(false);
      setAnswerFailed(true);
    }
  };
  // A permission is answered once: a double click or a second key must not reach the next card.
  const decided = useRef("");
  const decide = (choice: string) => {
    if (!session.permission) return;
    const id = `${session.id}:${session.permission.id}`;
    if (decided.current === id) return;
    decided.current = id;
    post(`/api/sessions/${session.id}/permission`, { choice }).catch(() => {
      if (decided.current === id) decided.current = ""; // it never arrived: let them try again
    });
  };
  const asking = session.question !== null;
  useEffect(() => {
    setAnswerFailed(false);
    setAnswering(false);
    setAnsweredKey(null);
  }, [questionKey]);

  // Someone may be typing when the card (or the window) comes to the front: a letter answers the
  // permission only after a short silence, and every key starts that silence again.
  const lastKey = useRef(0);
  useEffect(() => {
    const restart = () => {
      lastKey.current = performance.now();
    };
    restart();
    window.addEventListener("focus", restart);
    return () => window.removeEventListener("focus", restart);
  }, [session.id, session.permission?.id]);

  // E / O / R answer the permission card, 1 2 3 the question, unless you are typing in a field.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // A held key repeats: it must never answer the next card the user has not seen yet.
      if (event.repeat) return;
      const target = event.target as HTMLElement | null;
      if (event.ctrlKey || event.metaKey || event.altKey || target?.closest("input, textarea, select")) return;
      const key = event.key.toLowerCase();
      if (session.permission) {
        const quiet = performance.now() - lastKey.current >= QUIET_MS;
        lastKey.current = performance.now();
        const choice = { e: "allow", o: "always", r: "deny" }[key];
        if (choice && quiet) decide(choice);
      } else if (session.question && /^[1-9]$/.test(key)) {
        const option = session.question.options[Number(key) - 1];
        if (option) void answer(option);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const close = async () => {
    if (session.running && !(await confirm({ title: T("DESKTOP_CLOSE_TITLE"), text: T("DESKTOP_CLOSE_RUNNING"), yes: T("DESKTOP_CLOSE_YES"), no: T("DESKTOP_CLOSE_NO") }))) return;
    await app.close(session.id);
  };

  const tone = session.state === "waiting" ? "wait" : session.state === "running" ? "run" : "";
  const lastIsAsk = session.question !== null && session.messages[session.messages.length - 1]?.kind === "question";
  const messages = lastIsAsk ? session.messages.slice(0, -1) : session.messages;
  const blocks = blocksOf(messages);
  const lastPlan = blocks.filter((b) => "message" in b && b.message.plan).pop()?.key;
  const goTo = (step: number, mark: number | null) => {
    const live = session.running && step === session.strip.length - 1 && mark === null;
    if (live) toEnd();
    else setSelected({ step, block: blockAt(blocks, step, mark) });
    if (mark !== null) setOpenRow(mark);
  };

  return (
    <div className={["ws", session.strip.length > 0 && "ruled", mode === "hood" && "hood"].filter(Boolean).join(" ")}>
      {dialog}
      {session.strip.length > 0 && (
        <Strip
          steps={session.strip}
          interventions={session.interventions}
          meter={meter}
          running={session.running}
          open={stripOpen}
          onToggle={() => setStripOpen(!stripOpen)}
          selected={selected?.step ?? null}
          mark={openRow}
          onSelect={goTo}
        />
      )}
      <div className="cabin">
        <div className="cab-head">
          <h1 title={session.title}>{session.title}</h1>
          <span className={`tag ${tone}`}>
            <span className={`lamp ${session.running ? "live" : "off"}`} aria-hidden="true" />
            {L("DESKTOP_TAB_STATE", session.state)}
          </span>
          {session.steps > 0 && (
            <span className="t2 num" title={session.stepsTitle}>
              {T("DESKTOP_HEAD_STEP")} {session.steps}
              {session.duration && ` · ${session.duration}`}
            </span>
          )}
          <span className="grow" />
          {selected && (
            <button type="button" className="btn sm ghost" onClick={toEnd}>
              {T(session.running ? "DESKTOP_STRIP_LIVE" : "DESKTOP_STRIP_END")}
            </button>
          )}
          {session.changes > 0 && (
            <button type="button" className="btn sm ghost" onClick={() => app.go({ page: "session", id: session.id, view: "changes" })}>
              {session.changes} {T("DESKTOP_HEAD_FILES_CHANGED")}
              <Icon name="chevr" size={12} />
            </button>
          )}
          <IconButton icon="close" title={T("DESKTOP_CLOSE_TITLE")} onClick={() => void close()} />
        </div>

        <div
          className="chat"
          ref={chat}
          onScroll={(e) => {
            const box = e.currentTarget;
            const left = box.scrollHeight - box.scrollTop - box.clientHeight;
            follow.current = left < (follow.current ? 60 : 4); // left the end: only the very end takes it back
          }}
          onClick={(e) => {
            // Opening a row is reading it: the next event must not carry it away.
            if ((e.target as Element).closest('button.tl[aria-expanded="false"]')) follow.current = false;
          }}
        >
          <div className="col-read">
            {session.messages.length === 0 && (
              <div className="empty-line">
                <strong>{T("DESKTOP_SESSION_EMPTY_TITLE")}</strong>
                <span className="muted">{T("DESKTOP_SESSION_EMPTY_TEXT")}</span>
              </div>
            )}
            {blocks.map((block, index) => (
              <div key={block.key} className={selected && selected.block === block.key ? "blk sel" : "blk"}>
                {stepName(blocks, index) && (
                  <button type="button" className="stepno" title={session.strip[block.step!]?.label} onClick={() => goTo(block.step!, null)}>
                    {stepName(blocks, index)}
                  </button>
                )}
                {"found" in block ? <Discovery rows={block.found} sid={session.id} /> : (
                  <Row message={block.message} onMark={setOpenRow} latest={block.key === lastPlan} live={session.running} sid={session.id} />
                )}
              </div>
            ))}
            {session.permission && (
              <section className="ask-box" aria-label={T("NATIVE_PERMISSION_TITLE")}>
                <h3>
                  <Icon name="lock" size={16} />
                  {session.permission.title}
                </h3>
                {session.permission.diff && <DiffView rows={session.permission.diff} />}
                <div className="acts">
                  <button type="button" className="btn primary" onClick={() => decide("allow")}>
                    {T("PERM_ALLOW")} <kbd>E</kbd>
                  </button>
                  <button type="button" className="btn" onClick={() => decide("always")}>
                    {T("PERM_ALWAYS")} <kbd>O</kbd>
                  </button>
                  <button type="button" className="btn ghost" onClick={() => decide("deny")}>
                    {T("DESKTOP_TERM_DENY")} <kbd>R</kbd>
                  </button>
                </div>
              </section>
            )}
            {session.question && (
              <section className="ask-box" aria-label={T("DESKTOP_QUESTION_PLACEHOLDER")}>
                <h3>
                  <Icon name="q" size={16} />
                  {session.question.question}
                </h3>
                {session.question.why && <p className="why t2">{session.question.why}</p>}
                <div className="opts">
                  {session.question.options.map((option, index) => (
                    <button key={option} type="button" disabled={locked} onClick={() => void answer(option)}>
                      <kbd>{index + 1}</kbd>
                      {option}
                    </button>
                  ))}
                </div>
              </section>
            )}
            {answerFailed && <p className="note err" role="alert">{T("DESKTOP_SESSION_GONE")}</p>}
            {session.running && !session.permission && !session.question && session.status && (
              <p className="tl working" role="status">
                <span className="spin" aria-hidden="true" />
                <b>{session.status}</b>
              </p>
            )}
            {session.warning && <p className="warn-line">{session.warning}</p>}
            <div ref={end} />
          </div>
        </div>

        <div className="composer-wrap">
          {session.queued.map((text, index) => (
            <div key={index} className="queued" title={T(session.running ? "DESKTOP_QUEUED_TIP" : "DESKTOP_QUEUED_HELD_TIP")}>
              <span className="cap">{T(session.running ? "DESKTOP_QUEUED" : "DESKTOP_QUEUED_HELD")}</span>
              <span className="t">{text}</span>
              <button type="button" className="btn sm ghost" onClick={() => void takeBack(text)} title={T("DESKTOP_QUEUED_EDIT_TIP")}>
                {T("DESKTOP_QUEUED_EDIT")}
              </button>
            </div>
          ))}
          <Composer
            onSend={send}
            placeholder={asking ? T("DESKTOP_QUESTION_PLACEHOLDER") : T("DESKTOP_COMPOSER_PLACEHOLDER")}
            disabled={locked}
            seed={seed}
            errorText={T("DESKTOP_SESSION_GONE")}
            stop={session.running && !asking ? { onStop: () => void post(`/api/sessions/${session.id}/stop`) } : null}
            chips={
              <button type="button" className="chip" onClick={() => app.go({ page: "settings" })} title={T("DESKTOP_MODEL_TIP")}>
                <b>{session.label}</b>
              </button>
            }
          />
        </div>
      </div>

      <Ray key={session.id} session={session} meter={meter} mode={mode} open={openRow} onOpen={setOpenRow} />
    </div>
  );
}

/** `onMark` opens the same row of the harness list, for a note a layer left. `latest` marks the
 * newest plan; `live` says the task still runs. */
function Row(props: { message: Message; onMark: (n: number) => void; latest: boolean; live: boolean; sid: string }) {
  const { message, onMark, latest, live, sid } = props;
  const { kind, text, tool } = message;
  if (kind === "user") return <div className="user">{text}</div>;
  if (kind === "agent") return <Markdown text={text} />;
  if (kind === "part" && message.role)
    return (
      <div className="cr-chat">
        <Head role={message.role} size={32} mod={message.phase === "started" ? "lit" : message.phase === "failed" ? "error" : ""} />
        <span>{text}</span>
      </div>
    );
  if (message.plan) return <PlanRow plan={message.plan} latest={latest} live={live} />;
  if (kind === "tool" && tool) return <ToolLine tool={tool} sid={sid} />;
  if (kind === "note") {
    const [title, ...rest] = text.split(" · ");
    const body = rest.join(" · ");
    const line = (
      <>
        <span className="wd" aria-hidden="true" />
        <b>{title}</b>
        <span>{body}</span>
      </>
    );
    const mark = message.n;
    const inner = mark ? (
      <button type="button" className="to-row" onClick={() => onMark(mark)}>
        {line}
      </button>
    ) : (
      line
    );
    if (message.layer === "compaction") return <div className="cut">{mark ? inner : <span>{inner}</span>}</div>;
    return <div className="hxin">{inner}</div>;
  }
  if (kind === "question") return <div className="past"><Markdown text={text} /></div>;
  return <p className="note err">{text}</p>;
}

/** One call as a line. Once it has ended it opens in place: an edit shows its diff, a command its
 * output, anything else the text that came back. */
function ToolLine({ tool, sid }: { tool: ToolRow; sid: string }) {
  const [open, setOpen] = useState(false);
  const running = tool.status === "running";
  const verbs = running ? "DESKTOP_TOOL_VERBS_RUNNING" : "DESKTOP_TOOL_VERBS";
  const edit = tool.added !== null || tool.removed !== null;
  const line = (
    <>
      {running ? <span className="spin" aria-hidden="true" /> : <Icon name={VERB_ICON[tool.verb] ?? "exec"} size={16} />}
      <b>{L(verbs, tool.verb)}</b>
      <span className="arg" title={tool.target}>
        {tool.target}
      </span>
      <span className="out">
        {edit && (
          <span className="mono">
            {tool.added !== null && <span className="okc">+{tool.added}</span>}
            {tool.removed !== null && tool.removed > 0 && <span className="errc"> −{tool.removed}</span>}
          </span>
        )}
        {!edit && tool.outcome && (
          <span className={tool.bad ? "said errc" : "said"} title={tool.outcome}>
            {tool.outcome}
          </span>
        )}
        {seconds(tool.seconds) && <span className="num">{seconds(tool.seconds)}</span>}
        {tool.opens !== null && <Icon name={open ? "down" : "chevr"} size={12} />}
      </span>
    </>
  );
  if (tool.opens === null) return <div className="tl">{line}</div>;
  return (
    <div className="fold">
      <button type="button" className="tl" aria-expanded={open} onClick={() => setOpen(!open)}>
        {line}
      </button>
      {open && <ToolDetail path={`/api/sessions/${sid}/tool/${tool.opens}`} label={tool.target} fromEnd={tool.verb === "exec"} />}
    </div>
  );
}

/** `fromEnd`: a command opens at the end of its output, that is where an error is. */
function ToolDetail({ path, label, fromEnd }: { path: string; label: string; fromEnd: boolean }) {
  const { data, failed } = useResource<OpenedRow>(path);
  const box = useRef<HTMLDivElement>(null);
  const inner = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (data && fromEnd && inner.current) inner.current.scrollTop = inner.current.scrollHeight;
    if (data) box.current?.scrollIntoView({ block: "nearest" }); // opened at the bottom edge: bring it up
  }, [data, fromEnd]);
  if (!data) return failed ? <p className="tb said-note">{T("DESKTOP_ROW_FAILED")}</p> : null;
  return (
    <div className="tb" ref={box}>
      {data.notes.map((note) => (
        <p key={note} className="said-note">
          {note}
        </p>
      ))}
      <div className="tb-scroll" ref={inner} role="region" aria-label={label} tabIndex={0}>
        {data.rows.length > 0 ? <DiffView rows={data.rows} /> : <pre className="term">{data.text}</pre>}
      </div>
    </div>
  );
}

/** The agent writes the whole plan again each time: only the newest one starts open. */
function PlanRow({ plan, latest, live }: { plan: Plan; latest: boolean; live: boolean }) {
  const [chosen, setChosen] = useState<boolean | null>(null); // null: not touched, follow `latest`
  const open = chosen ?? latest;
  return (
    <div className="fold">
      <button type="button" className="tl" aria-expanded={open} onClick={() => setChosen(!open)}>
        <Icon name="plan" size={16} />
        <b>{T("DESKTOP_PLAN_TITLE")}</b>
        <span>{plan.text}</span>
        <span className="out">
          <Icon name={open ? "down" : "chevr"} size={12} />
        </span>
      </button>
      {open && (
        <ul className="tb plan plain">
          {plan.steps.map((item, index) => (
            <li key={index} className={item.status === "in_progress" ? "now" : ""}>
              <span className={`ck ${item.status} ${live && latest ? "live" : ""}`} role="img" aria-label={L("DESKTOP_PLAN_STATES", item.status)} />
              <span>{item.step}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Discovery({ rows, sid }: { rows: ToolRow[]; sid: string }) {
  const [open, setOpen] = useState(false);
  const reads = rows.filter((r) => r.verb === "read").length;
  const searches = rows.length - reads;
  const parts = [reads && `${reads} ${T("DESKTOP_TOOL_FILES_READ")}`, searches && `${searches} ${T("DESKTOP_TOOL_SEARCHES")}`].filter(Boolean);
  const total = rows.reduce((sum, r) => sum + (r.seconds ?? 0), 0);
  return (
    <div className="fold">
      <button type="button" className="tl" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Icon name="find" size={16} />
        <b>{T("DESKTOP_TOOL_DISCOVERY")}</b>
        <span>{parts.join(", ")}</span>
        <span className="out">
          {total > 0 && <span className="num">{seconds(Math.round(total * 10) / 10)}</span>}
          <Icon name={open ? "down" : "chevr"} size={12} />
        </span>
      </button>
      {open && (
        <div className="tb">
          {rows.map((row, index) => (
            <ToolLine key={index} tool={row} sid={sid} />
          ))}
        </div>
      )}
    </div>
  );
}
