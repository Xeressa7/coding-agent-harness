// The step strip: a thin ruler in Sade, open columns in Kaput acik. One tick or column per step,
// a harness wedge per note. The open form adds the verb, what it acted on, the outcome and time.
import { useEffect, useRef } from "react";
import { L, T } from "./texts";
import type { FlowItem, Session } from "./types";

function verbOf(step: FlowItem): string {
  return L(step.status === "running" ? "DESKTOP_FLOW_RUNNING" : "DESKTOP_FLOW_DONE", step.key);
}

function timeOf(step: FlowItem): string {
  if (step.status === "running") return T("DESKTOP_FLOW_NOW");
  return step.seconds !== null ? `${step.seconds.toLocaleString("tr")} ${T("DESKTOP_FLOW_SECONDS")}` : "";
}

function tipOf(step: FlowItem): string {
  return [verbOf(step), step.detail, step.outcome, timeOf(step)].filter(Boolean).join(" · ");
}

export function StepStrip({ session, hood }: { session: Session; hood: boolean }) {
  const track = useRef<HTMLDivElement>(null);
  const steps = session.flow;
  const runningStep = steps.some((s) => s.kind === "step" && s.status === "running");
  const label = T("DESKTOP_TERM_STEP_STRIP");

  useEffect(() => {
    if (hood && track.current) track.current.scrollLeft = track.current.scrollWidth;
  }, [hood, steps.length, session.running]);

  if (steps.length === 0 && !session.running) return null;

  let number = 0;
  const items = steps.map((step, index) => {
    if (step.kind === "note") return { step, index, number: null };
    number += 1;
    return { step, index, number };
  });

  if (hood) {
    return (
      <section className="steps open" aria-label={label}>
        <span className="steps-label cap">{label}</span>
        <div className="steps-track" role="list" ref={track}>
          {items.map(({ step, index, number: n }) =>
            step.kind === "note" ? (
              <div key={index} className="step-col note" role="listitem" title={step.detail}>
                <span className="wd" aria-hidden="true" />
                <span className="muted small">{step.detail}</span>
              </div>
            ) : (
              <div key={index} className={`step-col ${step.status}`} role="listitem">
                <span className="num muted">{n}</span>
                <span>{verbOf(step)}</span>
                {step.detail && <span className="step-detail muted small">{step.detail}</span>}
                {step.outcome && <span className="muted small">{step.outcome}</span>}
                <span className="num muted step-time">{timeOf(step)}</span>
              </div>
            ),
          )}
        </div>
      </section>
    );
  }

  return (
    <section className="steps" aria-label={label}>
      <span className="steps-label cap">{label}</span>
      <div className="steps-track" ref={track}>
        {items.map(({ step, index }) =>
          step.kind === "note" ? (
            <span key={index} className="step-note" title={step.detail}>
              <span className="wd" aria-hidden="true" />
            </span>
          ) : (
            <span key={index} className={`step-tick ${step.status}`} title={tipOf(step)} />
          ),
        )}
        {session.running && !runningStep && <span className="step-tick running" title={session.status} />}
      </div>
    </section>
  );
}
