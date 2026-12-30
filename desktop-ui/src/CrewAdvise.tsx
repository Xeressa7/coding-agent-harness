// Kadro without a model call: who has which job, every connected model for the chosen role with what
// is known about it, and a draft that is written only when applied. The rows keep the order of the
// report and nothing is marked as the best: the choice is the person's.
import { useState, type KeyboardEvent } from "react";
import { Head } from "./CrewArt";
import { thinking } from "./crewText";
import { L, T, table } from "./texts";
import type { AdviseNotice, AdvisePanel, AdvisePick, AdviseReply, AdviseRow, CrewRole, CrewRow } from "./types";

type Slot = "model" | "spare";
/** Posts one change below /api/crew and tells what came back; null when there was no answer. */
export type Send = (path: string, body: object) => Promise<AdviseReply | null>;

export const full = (pick: AdvisePick) => (pick.effort ? `${pick.value}#${pick.effort}` : pick.value);

/** `opening`: a saved crew was refused as it is, so its problems are shown without a change.
 * `onFresh` starts a draft that holds the leader only. */
export function CrewAdvise(props: { panel: AdvisePanel; reasons: CrewRow[]; reading: boolean; locked: boolean; opening: boolean; send: Send; onFresh: () => void }) {
  const { panel, reading, locked, send } = props;
  const [role, setRole] = useState<CrewRole>("main");
  const [slot, setSlot] = useState<Slot>("model");
  const [unfit, setUnfit] = useState(false);
  const row = panel.roles.find((r) => r.role === role) ?? panel.roles[0]!;
  const reason = props.reasons.find((r) => r.role === role)?.reason;
  const show = (next: CrewRole, at: Slot = "model") => {
    setRole(next);
    setSlot(at);
    setUnfit(false);
  };

  return (
    <>
      <div className="cr-adv">
        <section>
          <h2 className="cap rule">{T("DESKTOP_ADVISE_ROLES")}</h2>
          {panel.roles.map((r) => (
            <RoleButton key={r.role} row={r} on={r.role === role} saved={panel.saved} onPick={() => show(r.role)} />
          ))}
        </section>
        <section className="cr-adv-detail">
          <h2 className="cap rule">{L("DESKTOP_CREW_DRAWER_TITLES", role)}</h2>
          <Chosen row={row} slot={slot} onSlot={setSlot} locked={locked} send={send} panel={panel} reason={reason} />
          {reading ? (
            <p className="cr-comparing muted" role="status">
              <span className="spin" aria-hidden="true" />
              {T("DESKTOP_ADVISE_READING")}
            </p>
          ) : (
            <Alternatives row={row} slot={slot} unfit={unfit} onUnfit={() => setUnfit(!unfit)} locked={locked} send={send} panel={panel} />
          )}
        </section>
      </div>
      <DraftBar panel={panel} locked={locked} opening={props.opening} send={send} onShow={show} onFresh={props.onFresh} />
    </>
  );
}

function RoleButton({ row, on, saved, onPick }: { row: AdviseRow; on: boolean; saved: boolean; onPick: () => void }) {
  const idle = !row.working;
  return (
    <button type="button" className="cr-adv-role" aria-pressed={on} onClick={onPick}>
      <Head role={row.role} size={48} mod={idle && !row.draft ? "faded" : ""} />
      <span>
        <b>{L("ROLE_CREW_LABELS", row.role)}</b> <span className="muted">{L("DESKTOP_CREW_DUTIES", row.role)}</span>
        {row.now ? (
          <span className={`cr-adv-now ${row.changed ? "old" : ""}`}>
            {row.now.model}
            {idle && saved ? <small> · {T("DESKTOP_ADVISE_CLOSED")}</small> : row.shared ? null : <small> · {thinking(row.now.effort)}</small>}
          </span>
        ) : (
          !row.draft && <span className="cr-adv-now none">{T(row.role === "main" ? "DESKTOP_ADVISE_UNKNOWN" : "DESKTOP_ADVISE_NOBODY")}</span>
        )}
        {row.shared && !row.changed && <span className="muted cr-adv-shared">{T("DESKTOP_ADVISE_SHARED")}</span>}
        {row.changed && (
          <span className="cr-adv-now next">
            {row.draft ? row.draft.model : T(row.shared ? "DESKTOP_ADVISE_SHARED" : "DESKTOP_ADVISE_REMOVED")}
            {row.draft && <small> · {thinking(row.draft.effort)}</small>}
          </span>
        )}
        {row.spare_changed && row.draft_spare && (
          <span className="cr-adv-now next">
            <small>
              {T("DESKTOP_ADVISE_SLOT_SPARE")}: {row.draft_spare.model}
            </small>
          </span>
        )}
      </span>
    </button>
  );
}

interface Part {
  panel: AdvisePanel;
  row: AdviseRow;
  slot: Slot;
  locked: boolean;
  send: Send;
}

/** A first crew needs its leader in the draft too: the one at work now, unchanged. */
async function withLeader(panel: AdvisePanel, send: Send): Promise<boolean> {
  const main = panel.roles.find((r) => r.role === "main");
  if (panel.saved || !main?.now || main.draft) return true;
  return Boolean((await send("advise/draft", { role: "main", value: full(main.now) }))?.ok);
}

/** What the role has in the draft (or now), with its thinking level and what the change means. */
function Chosen({ panel, row, slot, onSlot, locked, send, reason }: Part & { onSlot: (slot: Slot) => void; reason: string | undefined }) {
  const pick = row.draft ?? row.now;
  const spare = row.draft ? row.draft_spare : row.now_spare;
  const levels = row.alternatives.find((a) => a.value === pick?.value)?.efforts ?? [];
  const setLevel = (level: string) => pick && void send("advise/draft", { role: row.role, value: full({ ...pick, effort: level || null }) });
  return (
    <div className="cr-adv-chosen">
      <div className="cr-levels" role="group" aria-label={T("DESKTOP_ADVISE_SLOT")}>
        {(["model", "spare"] as const).map((s) => (
          <button key={s} type="button" aria-pressed={slot === s} onClick={() => onSlot(s)}>
            {T(s === "model" ? "DESKTOP_ADVISE_SLOT_MODEL" : "DESKTOP_ADVISE_SLOT_SPARE")}
            {(s === "model" ? pick : spare) && <span className="mono">{(s === "model" ? pick : spare)!.model}</span>}
          </button>
        ))}
        <span className="grow" />
        {slot === "model" && row.role !== "main" && row.draft && (
          <button type="button" className="cr-u" disabled={locked} onClick={() => void send("advise/clear", { role: row.role })}>
            {T("DESKTOP_ADVISE_REMOVE")}
          </button>
        )}
        {slot === "spare" && spare && (
          <button type="button" className="cr-u" disabled={locked} onClick={() => void send("advise/fallback", { role: row.role, value: "" })}>
            {T("DESKTOP_ADVISE_REMOVE_SPARE")}
          </button>
        )}
      </div>
      {slot === "model" && pick && levels.length > 0 && (
        <div className="cr-levels" role="group" aria-label={T("DESKTOP_CREW_THINKING_LABEL")}>
          <span className="cap">{T("DESKTOP_CREW_THINKING_LABEL")}</span>
          {["", ...levels].map((level) => (
            <button key={level} type="button" disabled={locked} aria-pressed={(pick.effort ?? "") === level} onClick={() => setLevel(level)}>
              {L("DESKTOP_CREW_EFFORTS", level)}
            </button>
          ))}
        </div>
      )}
      {slot === "spare" && <p className="muted">{T(pick ? "DESKTOP_ADVISE_SPARE_NOTE" : "DESKTOP_ADVISE_SPARE_FIRST")}</p>}
      {slot === "model" && row.deltas.length > 0 && <p className="cr-adv-delta">{row.deltas.join(" · ")}</p>}
      {slot === "model" && !row.changed && panel.saved && row.working && reason && <p className="muted">{reason}</p>}
    </div>
  );
}

function Alternatives({ panel, row, slot, unfit, onUnfit, locked, send }: Part & { unfit: boolean; onUnfit: () => void }) {
  const pick = row.draft ?? row.now;
  if (slot === "spare" && !pick) return null;
  const spare = row.draft ? row.draft_spare : row.now_spare;
  const held = slot === "model" ? pick : spare;
  const before = slot === "model" ? row.now : row.now_spare;
  // A stand-in from the same provider would run out together with the model it stands in for.
  const all = slot === "model" ? row.alternatives : row.alternatives.filter((a) => a.provider !== pick?.provider);
  const fits = all.filter((a) => a.suitable || a.value === held?.value);
  const rest = all.filter((a) => !fits.includes(a));
  const choose = async (value: string, efforts: string[]) => {
    if (slot === "spare" || row.role !== "main") {
      if (!(await withLeader(panel, send))) return;
    }
    if (slot === "spare") return void send("advise/fallback", { role: row.role, value });
    if (row.now?.value === value) return void send("advise/draft", { role: row.role, value: full(row.now) });
    const level = pick?.effort && efforts.includes(pick.effort) ? `#${pick.effort}` : "";
    void send("advise/draft", { role: row.role, value: value + level });
  };
  const arrows = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const items = [...event.currentTarget.querySelectorAll<HTMLElement>("[role=radio]:not(:disabled)")];
    const at = items.indexOf(document.activeElement as HTMLElement);
    items[(at + (event.key === "ArrowDown" ? 1 : items.length - 1)) % items.length]?.focus();
  };
  if (all.length === 0) return <p className="muted">{T(slot === "spare" ? "DESKTOP_ADVISE_SPARE_NONE" : "DESKTOP_CREW_NONE")}</p>;
  return (
    <div className="cr-adv-list">
      <div className="cr-columns" aria-hidden="true">
        <span />
        <span className="cap">{T("DESKTOP_CREW_COL_MODEL")}</span>
        {Object.entries(table("DESKTOP_ADVISE_COLUMNS")).map(([key, label]) => (
          <span key={key} className="cap" title={L("DESKTOP_ADVISE_COLUMN_TIPS", key)}>
            {label}
          </span>
        ))}
      </div>
      <div role="radiogroup" aria-label={L("DESKTOP_CREW_DRAWER_TITLES", row.role)} onKeyDown={arrows}>
        {[...fits, ...(unfit ? rest : [])].map((alt) => (
          <button key={alt.value} type="button" role="radio" aria-checked={alt.value === held?.value} disabled={locked} className={`cr-option ${alt.suitable ? "" : "unfit"}`} onClick={() => void choose(alt.value, alt.efforts)}>
            <span className="cr-radio" aria-hidden="true" />
            <span className="cr-name">
              <b>{alt.name}</b>
              <span className="muted">
                {alt.provider_label}
                {alt.value === before?.value && ` · ${T("DESKTOP_CREW_CURRENT")}`}
                {alt.value === held?.value && alt.value !== before?.value && ` · ${T("DESKTOP_ADVISE_IN_DRAFT")}`}
              </span>
            </span>
            {alt.fit === null ? (
              <span className="cr-adv-num unknown">{T("DESKTOP_ADVISE_UNMEASURED")}</span>
            ) : (
              <span className="cr-adv-num fit">
                {Math.round(alt.fit)}
                <i aria-hidden="true">
                  <i style={{ width: `${Math.min(100, alt.fit)}%` }} />
                </i>
              </span>
            )}
            <Known text={alt.cost} />
            <Known text={alt.quota} detail={alt.quota_detail} under={alt.share} />
            <Known text={alt.context} />
            {alt.notes.length > 0 && <span className="cr-extra">{alt.notes.join(" · ")}</span>}
          </button>
        ))}
      </div>
      {rest.length > 0 && (
        <button type="button" className="cr-u" onClick={onUnfit} aria-expanded={unfit}>
          {T(unfit ? "DESKTOP_ADVISE_HIDE_UNFIT" : "DESKTOP_ADVISE_SHOW_UNFIT")} ({rest.length})
        </button>
      )}
      <p className="muted">{T("DESKTOP_ADVISE_NOTE")}</p>
    </div>
  );
}

function Known({ text, detail, under }: { text: string; detail?: string; under?: string }) {
  const unknown = text === T("DESKTOP_ADVISE_UNKNOWN") || text === T("DESKTOP_ADVISE_UNREADABLE");
  return (
    <span className={`cr-adv-num ${unknown ? "unknown" : ""}`} title={detail || undefined}>
      {text}
      {detail && <span className="cr-sr">{detail}</span>}
      {under && <small>{under}</small>}
    </span>
  );
}

/** Each one leads to the choice it is about. */
function Notices({ list, onShow }: { list: AdviseNotice[]; onShow: (role: CrewRole, slot: Slot) => void }) {
  return (
    <ul className="plain">
      {list.map(({ role, slot, text }) => (
        <li key={text}>
          {role ? (
            <button type="button" className="cr-adv-problem" onClick={() => onShow(role, slot)}>
              {text}
            </button>
          ) : (
            text
          )}
        </li>
      ))}
    </ul>
  );
}

/** What the draft changes, what stands in its way, and the one button that writes it. */
function DraftBar(props: { panel: AdvisePanel; locked: boolean; opening: boolean; send: Send; onShow: (role: CrewRole, slot: Slot) => void; onFresh: () => void }) {
  const { panel, locked, send, onShow } = props;
  const { draft } = panel;
  const [withMain, setWithMain] = useState(false);
  const main = panel.roles.find((r) => r.role === "main");
  const crewOn = panel.roles.some((r) => r.role !== "main" && r.working);
  if (draft.changes === 0 && !props.opening) return null;
  // The leader alone needs no crew: it is the plain model choice of the session.
  const alone = draft.only_main && main?.draft;
  const apply = async () => {
    if (alone) {
      const reply = await send("role", { role: "main", value: full(alone) });
      if (reply?.ok) await send("advise/reset", {});
      return;
    }
    const reply = await send("advise/apply", { include_main: draft.main_changed && withMain });
    if (reply?.ok) setWithMain(false);
  };
  const problems = alone && !crewOn ? [] : draft.problems;
  const warnings = alone && !crewOn ? [] : draft.warnings;
  return (
    <section className="cr-draft" aria-label={T("DESKTOP_ADVISE_DRAFT")}>
      <div>
        <p>
          <b className="cap">{T("DESKTOP_ADVISE_DRAFT")}</b> <span className="muted">{T("DESKTOP_ADVISE_DRAFT_NOTE")}</span>
        </p>
        {problems.length > 0 && (
          <div role="status">
            <p className={alone ? "muted" : "warn-line"}>{T(alone ? "DESKTOP_ADVISE_WARNINGS" : "DESKTOP_ADVISE_PROBLEMS")}</p>
            <Notices list={problems} onShow={onShow} />
          </div>
        )}
        {warnings.length > 0 && (
          <div role="status" className="cr-adv-heads-up">
            <p className="muted">{T("DESKTOP_ADVISE_HEADS_UP")}</p>
            <Notices list={warnings} onShow={onShow} />
          </div>
        )}
        {draft.main_changed && !alone && (
          <label className="cr-adv-main">
            <input type="checkbox" checked={withMain} disabled={locked} onChange={(e) => setWithMain(e.target.checked)} />
            <span>
              {T("DESKTOP_ADVISE_WITH_MAIN")} <span className="mono">{main?.draft?.model}</span>
              {!withMain && <span className="muted"> {T("DESKTOP_ADVISE_MAIN_STAYS")}</span>}
            </span>
          </label>
        )}
      </div>
      <div className="cr-actions">
        {panel.saved && problems.length > 0 && !alone && (
          <button type="button" className="cr-u" disabled={locked} title={T("DESKTOP_ADVISE_FRESH_TIP")} onClick={props.onFresh}>
            {T("DESKTOP_ADVISE_FRESH")}
          </button>
        )}
        <button type="button" className="cr-u" disabled={locked} onClick={() => void send("advise/reset", {})}>
          {T("DESKTOP_ADVISE_DISCARD")}
        </button>
        <button type="button" className="btn primary" disabled={locked || (!alone && !draft.can_apply)} onClick={() => void apply()}>
          {T(alone ? "DESKTOP_ADVISE_APPLY_MAIN" : "DESKTOP_ADVISE_APPLY")}
        </button>
      </div>
    </section>
  );
}
