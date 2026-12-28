// The step strip under the title bar. Thin, it is a ruler: a notch per step of the last task, a long
// one every fifth step and a wedge where the harness stepped in. Open, each step is a column: how
// long the model took, what it ran, how full the window was, and a row per layer that stepped in.
// Pressing a step takes the conversation there; the arrow keys move between steps.
import { useEffect, useRef, type KeyboardEvent } from "react";
import { T } from "./texts";
import type { Intervention, Meter, StepMark } from "./types";
import { Icon } from "./ui";
import { VERB_ICON } from "./verbs";

const ROOM = 24; // a short task does not stretch over the whole ruler
const AHEAD = 3; // empty notches after the live step
const WEDGES = 2; // most wedges drawn at one step: the label counts them all
const DENSE = 60; // from here on a notch is too narrow for a second wedge or a number
const TOOLS = 2; // most tool icons in one column
const BAR = 20; // px: the longest model time
const SLOW = 5; // seconds: a task of quick steps does not get full bars

interface Props {
  steps: StepMark[];
  interventions: Intervention[];
  meter: Meter | null;
  running: boolean;
  open: boolean;
  onToggle: () => void;
  selected: number | null;
  /** The open row of the harness list: its wedge is marked. */
  mark: number | null;
  onSelect: (step: number, mark: number | null) => void;
}

export function Strip(props: Props) {
  const { steps, running, selected, open } = props;
  const box = useRef<HTMLDivElement>(null);
  const last = steps.length - 1;
  const total = Math.max(ROOM, steps.length + (running ? AHEAD : 0));

  // A long task scrolls sideways: the newest step stays in sight while nothing is selected.
  useEffect(() => {
    if (selected === null && box.current) box.current.scrollLeft = box.current.scrollWidth;
  }, [steps.length, selected, open]);

  const press = (step: StepMark) => props.onSelect(step.n, step.marks[step.marks.length - 1] ?? null);
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const next = steps[Math.min(last, Math.max(0, (selected ?? last) + (event.key === "ArrowLeft" ? -1 : 1)))]!;
    press(next);
    box.current?.querySelector<HTMLElement>(`[data-notch="${next.n}"]`)?.focus();
  };
  const notch = (step: StepMark) => ({
    type: "button" as const,
    "data-notch": step.n,
    tabIndex: step.n === (selected ?? last) ? 0 : -1,
    "aria-pressed": selected === step.n,
    "aria-label": step.label,
    title: step.label,
    onClick: () => press(step),
  });

  return (
    <div className={open ? "strip open" : "strip"} role="group" aria-label={T("DESKTOP_TERM_STEP_STRIP")}>
      <button type="button" className="strip-name" aria-expanded={open} onClick={props.onToggle}>
        <Icon name={open ? "down" : "chevr"} size={12} />
        {T("DESKTOP_TERM_STEP_STRIP")}
      </button>
      {open ? (
        <>
          <div className="strip-legend" aria-hidden="true">
            <span>
              <i />
              {T("DESKTOP_STRIP_MODEL")}
            </span>
            <span>
              <span className="wd" />
              {T("DESKTOP_STRIP_HARNESS")}
            </span>
          </div>
          <Columns {...props} total={total} last={last} box={box} notch={notch} onKeyDown={onKeyDown} />
        </>
      ) : (
        <div className="strip-scroll" ref={box} onKeyDown={onKeyDown}>
          <Ruler steps={steps} total={total} live={running ? last : -1} notch={notch} />
        </div>
      )}
    </div>
  );
}

type NotchProps = (step: StepMark) => React.ButtonHTMLAttributes<HTMLButtonElement>;

function Ruler({ steps, total, live, notch }: { steps: StepMark[]; total: number; live: number; notch: NotchProps }) {
  const dense = total > DENSE;
  return (
    <div className="strip-ruler" style={{ gridTemplateColumns: `repeat(${total}, minmax(9px, 1fr))` }}>
      {steps.map((step) => {
        const five = step.n > 0 && step.n % 5 === 0;
        const wedges = Math.min(step.marks.length, dense ? 1 : WEDGES);
        return (
          <button key={step.n} className="notch" {...notch(step)}>
            {five && wedges === 0 && !dense && <span className="no">{step.n}</span>}
            {wedges > 0 ? (
              Array.from({ length: wedges }, (_, i) => <span key={i} className="wd" />)
            ) : (
              <i className={step.n === live ? "live" : five ? "five" : ""} />
            )}
          </button>
        );
      })}
      {Array.from({ length: total - steps.length }, (_, i) => (
        <span key={`g${i}`} className="notch ghost" aria-hidden="true">
          <i />
        </span>
      ))}
    </div>
  );
}

function Columns(
  props: Props & {
    total: number;
    last: number;
    box: React.RefObject<HTMLDivElement | null>;
    notch: NotchProps;
    onKeyDown: (event: KeyboardEvent) => void;
  },
) {
  const { steps, total, last, running, meter } = props;
  const byNumber = new Map(props.interventions.map((i) => [i.n, i]));
  const layers = new Map<string, string>(); // a row per layer, in the order they first stepped in
  for (const step of steps)
    for (const n of step.marks) {
      const found = byNumber.get(n);
      if (found && !layers.has(found.layer)) layers.set(found.layer, found.title);
    }
  const names = [...layers.keys()];
  const longest = Math.max(SLOW, ...steps.map((s) => s.seconds ?? 0));
  const rows = `18px 22px 18px 24px repeat(${names.length}, 18px)`;
  const summary = meter?.marks.find((m) => m.layer === "compaction");
  return (
    <div className="strip-body">
      <div className="strip-labels" style={{ gridTemplateRows: rows }}>
        <span style={{ gridRow: 2 }}>{T("DESKTOP_STRIP_TIME")}</span>
        <span style={{ gridRow: 3 }}>{T("DESKTOP_STRIP_TOOLS")}</span>
        <span style={{ gridRow: 4 }}>{T("DESKTOP_STRIP_CONTEXT")}</span>
        {names.map((layer, i) => (
          <span key={layer} style={{ gridRow: 5 + i }}>
            {layers.get(layer)}
          </span>
        ))}
        {names.length > 0 && <i className="strip-band" style={{ gridRow: `5 / ${5 + names.length}` }} />}
      </div>
      <div className="strip-scroll" ref={props.box} onKeyDown={props.onKeyDown}>
        <div className="strip-cols" style={{ gridTemplateColumns: `repeat(${total}, minmax(30px, 1fr))`, gridTemplateRows: rows }}>
          {["ctx", ...names].map((name, i) => (
            <i key={name} className="strip-line" style={{ gridRow: 4 + i }} />
          ))}
          <Curve steps={steps} total={total} window={meter?.context?.window ?? null} limit={summary?.percent ?? null} />
          {steps.map((step) => {
            const live = running && step.n === last;
            const column = step.n + 1;
            return (
              <div key={step.n} className="strip-col">
                <button className="col bk" style={{ gridColumn: column }} {...props.notch(step)} />
                <span className={live ? "axis live" : "axis"} style={{ gridColumn: column }}>
                  {step.n || T("DESKTOP_RAY_START")}
                </span>
                <span className="cell" style={{ gridColumn: column, gridRow: 2 }}>
                  {step.seconds !== null && <i className="mbar" style={{ height: Math.max(3, Math.round((step.seconds / longest) * BAR)) }} />}
                  {step.seconds === null && live && <i className="mbar live" />}
                </span>
                <span className="cell tools" style={{ gridColumn: column, gridRow: 3 }}>
                  {step.tools.slice(0, TOOLS).map((tool, i) => (
                    <span key={i} className={tool.bad ? "errc" : ""}>
                      <Icon name={VERB_ICON[tool.verb] ?? "exec"} size={12} />
                    </span>
                  ))}
                </span>
                {[...new Map(step.marks.map((n) => [byNumber.get(n)?.layer, n] as const))].map(([layer, n]) => {
                  const item = byNumber.get(n);
                  if (!item || !layer) return null;
                  const name = `${item.title}: ${item.summary}`;
                  return (
                    <button
                      key={n}
                      type="button"
                      className="mark"
                      style={{ gridColumn: column, gridRow: 5 + names.indexOf(layer) }}
                      aria-label={name}
                      title={name}
                      aria-pressed={props.mark === n}
                      onClick={() => props.onSelect(step.n, n)}
                    >
                      <span className="wd" />
                    </button>
                  );
                })}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

/** How full the window was after each step, as a stepped line; the dotted line is where the summary
 * layer steps in. With an unknown window the line only compares the steps with each other. */
function Curve({ steps, total, window, limit }: { steps: StepMark[]; total: number; window: number | null; limit: number | null }) {
  const known = steps.filter((s) => s.context !== null);
  if (known.length === 0) return null;
  const top = window ?? Math.max(...known.map((s) => s.context!)) * 1.2;
  const first = known[0]!.n;
  const end = known[known.length - 1]!.n;
  let level = 0;
  let path = "";
  for (let n = first; n <= end; n++) {
    level = steps[n]?.context ?? level;
    const y = Math.max(0, 100 - (level / top) * 100).toFixed(1);
    path += `${path ? "L" : "M"}${n} ${y}L${n + 1} ${y}`;
  }
  return (
    <svg className="strip-curve" viewBox={`0 0 ${total} 100`} preserveAspectRatio="none" aria-hidden="true">
      <path className="fill" d={`${path}L${end + 1} 100L${first} 100Z`} />
      <path className="line" d={path} />
      {window && limit !== null && <path className="limit" d={`M0 ${100 - limit}H${total}`} />}
    </svg>
  );
}
