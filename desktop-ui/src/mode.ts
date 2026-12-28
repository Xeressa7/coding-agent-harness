// The workspace density: Sade (default) or Kaput acik. The title bar sets it, the work area and
// the ray read it, and the choice is shared and kept between runs.
import { useSyncExternalStore } from "react";

export type Density = "sade" | "kaput";

const KEY = "openhood.mode";
const listeners = new Set<() => void>();

function read(): Density {
  const stored = localStorage.getItem(KEY);
  return stored === "kaput" || stored === "sade" ? stored : "sade";
}

export function setMode(next: Density): void {
  localStorage.setItem(KEY, next);
  listeners.forEach((fn) => fn());
}

export function useMode(): Density {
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
