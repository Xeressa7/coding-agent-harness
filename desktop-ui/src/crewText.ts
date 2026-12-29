// Small wordings both crew screens share. The words come from the catalog, the numbers from here.
import { L, T } from "./texts";

/** A change that got no answer: the session was closed (404), or the sidecar is gone. */
export const lost = (error: unknown) =>
  T(String(error).endsWith(": 404") ? "DESKTOP_SESSION_GONE" : "DESKTOP_LINK_LOST");

export const money = (value: number) => `$${value.toFixed(3).replace(".", ",")}`;

export function duration(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  const unit = T("DESKTOP_FLOW_SECONDS");
  if (whole < 60) return `${whole} ${unit}`;
  return `${Math.floor(whole / 60)} ${T("DESKTOP_CREW_MINUTES")} ${String(whole % 60).padStart(2, "0")} ${unit}`;
}

export function quota(choice: { tasks_per_month: number | null; unlimited: boolean }): string {
  if (choice.unlimited) return T("DESKTOP_CREW_UNLIMITED");
  if (choice.tasks_per_month === null) return T("DESKTOP_CREW_NO_QUOTA");
  return T("DESKTOP_CREW_PER_MONTH").replace("{n}", String(choice.tasks_per_month));
}

export function thinking(effort: string | null | undefined): string {
  const level = L("DESKTOP_CREW_EFFORTS", effort ?? "");
  const word = T("DESKTOP_CREW_THINKING");
  return effort === "none" ? `${word} ${level}` : `${level} ${word}`;
}
