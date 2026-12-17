// The second view beside the one in front (the conversation next to files, the timeline next to the
// diff). The title bar sets it and the session view reads it, so the choice lives here, shared.
import { useSyncExternalStore } from "react";
import type { View } from "./ctx";

const KEY = "openhood.side";
const listeners = new Set<() => void>();

function read(): View | "" {
  return (localStorage.getItem(KEY) as View | null) ?? "";
}

export function setSide(next: View | ""): void {
  localStorage.setItem(KEY, next);
  listeners.forEach((fn) => fn());
}

export function useSide(): View | "" {
  return useSyncExternalStore(
    (fn) => {
      listeners.add(fn);
      return () => {
        listeners.delete(fn);
      };
    },
    read,
  );
}
