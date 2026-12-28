// The step strip under the title bar, drawn as a ruler: a notch per step of the last task, a long
// one every fifth step and a wedge where the harness stepped in. Pressing a step takes the
// conversation there; the arrow keys move between steps.
import { useEffect, useRef, type KeyboardEvent } from "react";
import { T } from "./texts";
import type { StepMark } from "./types";

const ROOM = 24; // a short task does not stretch over the whole ruler
const AHEAD = 3; // empty notches after the live step
const WEDGES = 2; // most wedges drawn at one step: the label counts them all
const DENSE = 60; // from here on a notch is too narrow for a second wedge or a number

export function Strip(props: { steps: StepMark[]; running: boolean; selected: number | null; onSelect: (step: number, mark: number | null) => void }) {
  const { steps, running, selected } = props;
  const box = useRef<HTMLDivElement>(null);
  const last = steps.length - 1;
  const total = Math.max(ROOM, steps.length + (running ? AHEAD : 0));
  const dense = total > DENSE;

  // A long task scrolls sideways: the newest step stays in sight while nothing is selected.
  useEffect(() => {
    if (selected === null && box.current) box.current.scrollLeft = box.current.scrollWidth;
  }, [steps.length, selected]);

  const press = (step: StepMark) => props.onSelect(step.n, step.marks[step.marks.length - 1] ?? null);
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const next = steps[Math.min(last, Math.max(0, (selected ?? last) + (event.key === "ArrowLeft" ? -1 : 1)))]!;
    press(next);
    box.current?.querySelector<HTMLElement>(`[data-notch="${next.n}"]`)?.focus();
  };

  return (
    <div className="strip" role="group" aria-label={T("DESKTOP_TERM_STEP_STRIP")}>
      <span className="strip-name">{T("DESKTOP_TERM_STEP_STRIP")}</span>
      <div className="strip-scroll" ref={box} onKeyDown={onKeyDown}>
        <div className="strip-ruler" style={{ gridTemplateColumns: `repeat(${total}, minmax(9px, 1fr))` }}>
          {steps.map((step) => {
            const live = running && step.n === last;
            const five = step.n > 0 && step.n % 5 === 0;
            const wedges = Math.min(step.marks.length, dense ? 1 : WEDGES);
            return (
              <button
                key={step.n}
                type="button"
                className="notch"
                data-notch={step.n}
                tabIndex={step.n === (selected ?? last) ? 0 : -1}
                aria-pressed={selected === step.n}
                aria-label={step.label}
                title={step.label}
                onClick={() => press(step)}
              >
                {five && wedges === 0 && !dense && <span className="no">{step.n}</span>}
                {wedges > 0 ? (
                  Array.from({ length: wedges }, (_, i) => <span key={i} className="wd" />)
                ) : (
                  <i className={live ? "live" : five ? "five" : ""} />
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
      </div>
    </div>
  );
}
