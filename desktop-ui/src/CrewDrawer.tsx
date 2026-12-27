// The change drawer: every model of the connected providers for one role, suitable first, from the right.
// Esc closes it, the focus stays inside and goes back to the button that opened it.
import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { post } from "./api";
import { quota, thinking } from "./crewText";
import { L, T } from "./texts";
import type { CrewCandidate, CrewChoice, CrewRole, Outcome } from "./types";
import { Icon, useResource } from "./ui";

const KINDS = ["image", "video", "audio"] as const;

export function CrewDrawer(props: {
  role: CrewRole;
  session: string | undefined;
  busy: boolean;
  current: CrewChoice;
  head: ReactNode;
  onClose: () => void;
  onSaved: (outcome: Outcome) => void;
}) {
  const { role, session, current, onClose } = props;
  const { data, failed } = useResource<{ candidates: CrewCandidate[] }>("/api/crew/candidates", { role, session });
  const now = `${current.provider}/${current.model}`;
  const effortNow = current.effort ?? "";
  const [picked, setPicked] = useState(now);
  const [effort, setEffort] = useState(effortNow);
  const [refused, setRefused] = useState("");
  const [saving, setSaving] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  const close = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    close.current?.focus();
    return () => opener?.focus();
  }, []);
  useEffect(() => {
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const trap = (event: KeyboardEvent) => {
    if (event.key !== "Tab") return;
    const items = [...(panel.current?.querySelectorAll<HTMLElement>("button:not(:disabled)") ?? [])];
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last?.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first?.focus();
    }
  };
  const arrows = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const items = [...event.currentTarget.querySelectorAll<HTMLElement>("[role=radio]:not(:disabled)")];
    const at = items.indexOf(document.activeElement as HTMLElement);
    items[(at + (event.key === "ArrowDown" ? 1 : items.length - 1)) % items.length]?.focus();
  };

  const rows = data?.candidates ?? [];
  const chosen = rows.find((r) => r.value === picked);
  const levels = chosen?.efforts ?? [];
  const pick = (row: CrewCandidate) => {
    setRefused("");
    setPicked(row.value);
    setEffort((level) => (row.value === now ? effortNow : row.efforts.includes(level) ? level : ""));
  };
  const changed = chosen !== undefined && (picked !== now || effort !== effortNow);
  const save = async () => {
    setSaving(true);
    setRefused("");
    try {
      const value = effort ? `${picked}#${effort}` : picked;
      const outcome = await post<Outcome>("/api/crew/role", { role, value }, { session });
      if (outcome.ok) props.onSaved(outcome);
      else setRefused(outcome.text);
    } catch {
      setRefused(T("DESKTOP_LINK_LOST"));
    } finally {
      setSaving(false);
    }
  };

  const groups = [
    { key: "DESKTOP_CREW_FITS", rows: rows.filter((r) => !r.training && r.suitable) },
    { key: "DESKTOP_CREW_UNFIT", rows: rows.filter((r) => !r.training && !r.suitable) },
    { key: "DESKTOP_CREW_CONTRIBUTORS", rows: rows.filter((r) => r.training) },
  ].filter((g) => g.rows.length > 0);

  const row = (item: CrewCandidate) => {
    const blind = role === "designer" && item.inputs.image === false; // the sidecar refuses it
    const why = item.training ? (blind ? T("CREW_NEEDS_IMAGE") : "") : item.reason;
    return (
      <button key={item.value} type="button" role="radio" aria-checked={item.value === picked} disabled={blind} className="cr-option" onClick={() => pick(item)}>
        <span className="cr-radio" aria-hidden="true" />
        <span className="cr-name">
          <b>{item.name}</b>
          <span className="muted">
            {item.provider_label}
            {item.value === now && ` · ${T("DESKTOP_CREW_CURRENT")}`}
          </span>
        </span>
        <span className="cr-inputs">
          {KINDS.map((kind) => {
            const takes = item.inputs[kind];
            const said = takes === null ? T("DESKTOP_CREW_INPUT_UNKNOWN") : takes ? T("DESKTOP_CREW_INPUT_YES") : T("DESKTOP_CREW_INPUT_NO");
            return (
              <span key={kind} className={takes === null ? "unknown" : takes ? "yes" : "no"} title={`${L("DESKTOP_CREW_INPUT_KINDS", kind)}: ${said}`}>
                <i aria-hidden="true" />
                {L("DESKTOP_CREW_INPUT_KINDS", kind)}
                <span className="cr-sr">{said}</span>
              </span>
            );
          })}
        </span>
        <span className="cr-quota">{quota(item)}</span>
        {(why || item.training) && (
          <span className="cr-extra">
            {why && <span>{why}</span>}
            {item.training && <span className="cr-flag">{T("DESKTOP_CREW_TRAINING_TAG")}</span>}
          </span>
        )}
      </button>
    );
  };

  return (
    <div className="cr-scrim" onClick={onClose} role="presentation">
      <div ref={panel} className="cr-drawer" role="dialog" aria-modal="true" aria-label={L("DESKTOP_CREW_DRAWER_TITLES", role)} onClick={(e) => e.stopPropagation()} onKeyDown={trap}>
        <header>
          {props.head}
          <div>
            <h2>{L("DESKTOP_CREW_DRAWER_TITLES", role)}</h2>
            <span className="muted">{L("DESKTOP_CREW_DUTIES", role)}</span>
          </div>
          <button ref={close} type="button" className="icon-btn" onClick={onClose} aria-label={T("DESKTOP_CREW_CLOSE")} title={T("DESKTOP_CREW_CLOSE")}>
            <Icon name="close" size={16} />
          </button>
        </header>
        <p className="cr-now muted">
          {T("DESKTOP_CREW_NOW")} <b>{current.model}</b> · {thinking(current.effort)}
        </p>
        <div className="cr-list">
          <div className="cr-columns" aria-hidden="true">
            <span />
            <span className="cap">{T("DESKTOP_CREW_COL_MODEL")}</span>
            <span className="cap">{T("DESKTOP_CREW_COL_INPUTS")}</span>
            <span className="cap">{T("DESKTOP_CREW_COL_QUOTA")}</span>
          </div>
          {!data && <p className="muted" role="status">{failed ? T("DESKTOP_CREW_FAILED") : T("DESKTOP_CREW_LOADING")}</p>}
          {data && rows.length === 0 && <p className="muted">{T("DESKTOP_CREW_NONE")}</p>}
          <div role="radiogroup" aria-label={L("DESKTOP_CREW_DRAWER_TITLES", role)} onKeyDown={arrows}>
            {groups.map((group) => (
              <div key={group.key}>
                <h3 className="cap rule">{T(group.key)}</h3>
                {group.rows.map(row)}
              </div>
            ))}
          </div>
        </div>
        {(refused || props.busy) && <p className="cr-refused" role="alert">{refused || T("CREW_BUSY")}</p>}
        <footer>
          {levels.length > 0 && (
            <div className="cr-levels" role="group" aria-label={T("DESKTOP_CREW_THINKING_LABEL")}>
              <span className="cap">{T("DESKTOP_CREW_THINKING_LABEL")}</span>
              {["", ...levels].map((level) => (
                <button key={level} type="button" aria-pressed={effort === level} onClick={() => setEffort(level)}>
                  {L("DESKTOP_CREW_EFFORTS", level)}
                </button>
              ))}
            </div>
          )}
          <span className="grow" />
          <button type="button" className="cr-u" onClick={onClose}>{T("DESKTOP_CREW_CANCEL")}</button>
          <button type="button" className="btn primary" disabled={!changed || saving || props.busy} onClick={() => void save()}>
            {changed ? T("DESKTOP_CREW_PICK") : T("DESKTOP_CREW_UNCHANGED")}
          </button>
        </footer>
      </div>
    </div>
  );
}
