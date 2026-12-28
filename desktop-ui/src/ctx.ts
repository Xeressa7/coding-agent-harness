// What every view shares: where the window is, the open sessions and the "something changed"
// counters the sidecar's pushes bump.
import { createContext, useContext } from "react";
import type { CrewView, Session } from "./types";

export type View = "work" | "crew" | "changes" | "terminal" | "files" | "inside" | "timeline" | "compare";
export type Route =
  | { page: "home" }
  | { page: "session"; id: string; view: View }
  | { page: "projects" | "tasks" | "memory" | "custom" | "settings" };

export interface App {
  route: Route;
  go: (route: Route) => void;
  sessions: Record<string, Session>;
  /** The session last looked at: settings apply to it. */
  front: string | undefined;
  ticks: { sidebar: number; home: number; project: number; connections: number; compare: number; crew_setup: number };
  /** The crew view of the sessions, as pushed. */
  crews: Record<string, CrewView>;
  crewLoaded: (id: string, view: CrewView) => void;
  start: (text: string) => Promise<void>;
  openSaved: (key: string) => Promise<void>;
  close: (id: string) => Promise<void>;
  /** A text waiting in the start page's box (a suggestion, a review request). */
  seed: { text: string; n: number } | undefined;
  suggest: (text: string) => void;
  bump: () => void;
  /** Opens the provider sign-in window. */
  connect: () => void;
  /** Opens the command palette. */
  palette: () => void;
}

export const AppContext = createContext<App | null>(null);

export function useApp(): App {
  const value = useContext(AppContext);
  if (!value) throw new Error("no app context");
  return value;
}
