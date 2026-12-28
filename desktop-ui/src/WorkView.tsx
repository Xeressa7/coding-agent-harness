// The work area in Sade mode: the task's header, the conversation as rows (what you said, what the
// model said, what it did), the box to write in, and beside it the list of what the harness did.
import { useEffect, useRef, useState } from "react";
import { post } from "./api";
import { Composer } from "./Composer";
import { useApp } from "./ctx";
import { useConfirm } from "./Dialog";
import { DiffView } from "./DiffView";
import { Markdown } from "./markdown";
import { Ray } from "./Ray";
import { Strip } from "./Strip";
import { T, L } from "./texts";
import type { Message, Plan, Session, ToolRow } from "./types";
import { Icon, IconButton, type IconName } from "./ui";

const VERB_ICON: Record<string, IconName> = {
  read: "read",
  search: "find",
  write: "write",
  exec: "exec",
  network: "find",
  plan: "plan",
  agent: "agent",
  other: "exec",
};

/** A tool row, or a fold of several reads and searches in a row. */
type Block = { key: number; step?: number } & ({ message: Message } | { found: ToolRow[] });

function blocksOf(messages: Message[]): Block[] {
  const out: Block[] = [];
  let run: ToolRow[] = [];
  let start = 0; // index of the first row of the run: it keys the fold, so a growing fold keeps its state
  const flush = () => {
    const step = messages[start]?.step;
    if (run.length > 1) out.push({ key: start, step, found: run });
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

/** Where the conversation goes for a step: its first row, else the last row before it. */
function blockAt(blocks: Block[], step: number, mark: number | null): number | null {
  const own = mark === null ? undefined : blocks.find((b) => "message" in b && b.message.n === mark);
  const first = own ?? blocks.find((b) => b.step === step);
  if (first) return first.key;
  const known = blocks.filter((b) => b.step !== undefined);
  const before = known.filter((b) => b.step! < step).pop();
  return (before ?? known[0])?.key ?? null;
}

function seconds(value: number | null): string {
  return value === null ? "" : `${String(value).replace(".", ",")} ${T("DESKTOP_FLOW_SECONDS")}`;
}

const QUIET_MS = 500; // silence before a letter may answer a permission card

export function WorkView({ session }: { session: Session }) {
  const app = useApp();
  const end = useRef<HTMLDivElement | null>(null);
  const chat = useRef<HTMLDivElement | null>(null);
  const [selected, setSelected] = useState<{ step: number; block: number | null } | null>(null); // null: the live end
  const [openRow, setOpenRow] = useState<number | null>(null);
  useEffect(() => {
    setSelected(null);
    setOpenRow(null);
  }, [session.id]);
  useEffect(() => {
    if (session.running) setSelected(null); // a new task starts the steps again
  }, [session.running]);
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
    if (!selected) end.current?.scrollIntoView({ block: "end" }); // looking at a step: leave it in sight
  }, [session.messages, session.permission, session.question, selected]);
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
    setSelected(live ? null : { step, block: blockAt(blocks, step, mark) });
    if (mark !== null) setOpenRow(mark);
  };

  return (
    <div className={session.strip.length > 0 ? "ws ruled" : "ws"}>
      {dialog}
      {session.strip.length > 0 && <Strip steps={session.strip} running={session.running} selected={selected?.step ?? null} onSelect={goTo} />}
      <div className="cabin">
        <div className="cab-head">
          <h1 title={session.title}>{session.title}</h1>
          <span className={`tag ${tone}`}>
            <span className={`lamp ${session.running ? "live" : "off"}`} aria-hidden="true" />
            {L("DESKTOP_TAB_STATE", session.state)}
          </span>
          {session.steps > 0 && (
            <span className="t2 num">
              {T("DESKTOP_HEAD_STEP")} {session.steps}
              {session.duration && ` · ${session.duration}`}
            </span>
          )}
          <span className="grow" />
          {selected && (
            <button type="button" className="btn sm ghost" onClick={() => setSelected(null)}>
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

        <div className="chat" ref={chat}>
          <div className="col-read">
            {session.messages.length === 0 && (
              <div className="empty-line">
                <strong>{T("DESKTOP_SESSION_EMPTY_TITLE")}</strong>
                <span className="muted">{T("DESKTOP_SESSION_EMPTY_TEXT")}</span>
              </div>
            )}
            {blocks.map((block) => (
              <div key={block.key} className={selected && selected.block === block.key ? "blk sel" : "blk"}>
                {"found" in block ? <Discovery rows={block.found} /> : (
                  <Row message={block.message} onMark={setOpenRow} latest={block.key === lastPlan} live={session.running} />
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
          <Composer
            onSend={send}
            placeholder={asking ? T("DESKTOP_QUESTION_PLACEHOLDER") : T("DESKTOP_COMPOSER_PLACEHOLDER")}
            disabled={locked || (session.running && !asking)}
            hint={T("DESKTOP_COMPOSER_BUSY")}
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

      <Ray key={session.id} session={session} open={openRow} onOpen={setOpenRow} />
    </div>
  );
}

/** `onMark` opens the same row of the harness list, for a note a layer left. `latest` marks the
 * newest plan; `live` says the task still runs. */
function Row({ message, onMark, latest, live }: { message: Message; onMark: (n: number) => void; latest: boolean; live: boolean }) {
  const { kind, text, tool } = message;
  if (kind === "user") return <div className="user">{text}</div>;
  if (kind === "agent") return <Markdown text={text} />;
  if (message.plan) return <PlanRow plan={message.plan} latest={latest} live={live} />;
  if (kind === "tool" && tool) return <ToolLine tool={tool} />;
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

function ToolLine({ tool }: { tool: ToolRow }) {
  const running = tool.status === "running";
  const verbs = running ? "DESKTOP_TOOL_VERBS_RUNNING" : "DESKTOP_TOOL_VERBS";
  const failed = tool.status === "failed";
  const edit = tool.added !== null || tool.removed !== null;
  return (
    <div className="tl">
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
          <span className={failed ? "said errc" : "said"} title={tool.outcome}>
            {tool.outcome}
          </span>
        )}
        {seconds(tool.seconds) && <span className="num">{seconds(tool.seconds)}</span>}
      </span>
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

function Discovery({ rows }: { rows: ToolRow[] }) {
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
            <ToolLine key={index} tool={row} />
          ))}
        </div>
      )}
    </div>
  );
}
