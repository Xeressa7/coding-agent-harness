// The live flow of the current task: one node per step on a vertical line. Each step says what the
// agent did in plain words, what it acted on, how long it took and the tool's own short outcome.
// A harness layer stepping in is its own warning row. Only what the events carry is shown.
import { useEffect, useRef } from "react";
import { L, T } from "./texts";
import type { Session } from "./types";

export function Flow({ session }: { session: Session }) {
  const list = useRef<HTMLOListElement>(null);
  const steps = session.flow;
  const running = steps.some((s) => s.kind === "step" && s.status === "running");
  const thinking = session.running && !running;

  useEffect(() => {
    if (session.running && list.current) list.current.scrollTop = list.current.scrollHeight;
  }, [steps.length, session.running, session.status]);

  if (steps.length === 0 && !thinking) return <p className="muted small">{T("DESKTOP_FLOW_NONE")}</p>;
  let number = 0;
  return (
    <ol className="flow" ref={list}>
      {steps.map((step, index) => {
        if (step.kind === "note") {
          return (
            <li key={index} className="flow-note">
              {step.detail}
            </li>
          );
        }
        number += 1;
        const verb = L(step.status === "running" ? "DESKTOP_FLOW_RUNNING" : "DESKTOP_FLOW_DONE", step.key);
        const detail = [step.detail, step.outcome].filter(Boolean).join(" · ");
        return (
          <li key={index} className={`flow-step ${step.status}`}>
            <span className="flow-dot">{number}</span>
            <span className="flow-body">
              <span className="flow-verb">{verb}</span>
              {detail && <span className="muted small break">{detail}</span>}
            </span>
            <span className="muted small flow-time">
              {step.seconds !== null ? `${step.seconds.toLocaleString("tr")} ${T("DESKTOP_FLOW_SECONDS")}` : step.status === "running" ? T("DESKTOP_FLOW_NOW") : ""}
            </span>
          </li>
        );
      })}
      {thinking && (
        <li className="flow-step running">
          <span className="flow-dot">{number + 1}</span>
          <span className="flow-body">
            <span className="flow-verb">{session.status}</span>
          </span>
          <span className="muted small flow-time">{T("DESKTOP_FLOW_NOW")}</span>
        </li>
      )}
    </ol>
  );
}
